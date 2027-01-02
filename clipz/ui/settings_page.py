"""Settings: a list of topics, plain-language rows, live hotkey status, and a save bar that shows up when needed."""

from __future__ import annotations

import copy
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import __version__, autostart, detector, integrations
from ..config import DEFAULT_CONFIG, expand_path
from ..global_shortcuts import (
    HOTKEY_LABELS,
    HotkeyState,
    global_shortcut_problem,
    global_shortcut_warning,
)
from ..games_live import LOUD_WORKS_HERE
from ..sysinfo import IS_MACOS, IS_WINDOWS
from .cards import edge
from .game_rules import GameRules
from .gameart import GameArt
from .watcher_dialog import WatcherDialog
from .widgets import Decimal, Number, SettingsCard, ShortcutRow, ToggleSwitch, setting_row

Qt = QtCore.Qt

SHORTCUT_LABELS: dict[str, str] = {**HOTKEY_LABELS, "open_settings": "Open settings"}

SECTIONS = [
    ("general", "General"),
    ("capture", "Recording"),
    ("library", "Library"),
    ("autoclip", "Auto-clipping"),
    ("overlay", "Overlay"),
    ("shortcuts", "Hotkeys"),
]
_IS_LINUX = not (IS_WINDOWS or IS_MACOS)
_MAC_MIC = ("default", "The one your Mac uses")
_FIELD = 210  # every control in the right column is this wide, so they line up


class _GamesWorker(QtCore.QThread):
    """Looks through the game libraries off the UI thread (they can live on a sleeping external drive)."""

    done = QtCore.pyqtSignal(list, list)  # names of the installed games, state of the files that some of them need

    def __init__(self, cfg: dict[str, Any], parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg

    def run(self) -> None:
        names: list[str] = []
        statuses: list[Any] = []
        try:
            names = [game.name for game in detector.games_on_this_computer(self._cfg)]
            statuses = integrations.detect(self._cfg)
        except Exception:  # noqa: BLE001 (a scan problem must not break the settings page)
            traceback.print_exc()
        self.done.emit(names, statuses)


class Choice(QtWidgets.QComboBox):
    """A list that shows plain words and stores the config's own values."""

    def __init__(self, options: list[tuple[str, str]], *, editable: bool = False) -> None:
        super().__init__()
        self.setEditable(editable)
        if editable:
            self.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
        self.set_options(options)

    def set_options(self, options: list[tuple[str, str]]) -> None:
        self.clear()
        for value, label in options:
            self.addItem(label, value)

    def value(self) -> str:
        text = self.currentText().strip()
        index = self.findText(text, Qt.MatchFlag.MatchExactly)
        return str(self.itemData(index)) if index >= 0 else text

    def set_value(self, value: str) -> None:
        index = self.findData(value)
        if index < 0:
            if self.isEditable():
                self.setCurrentIndex(-1)
                self.setEditText(value)
                return
            self.addItem(value, value)  # something set by hand in the config file stays selectable
            index = self.count() - 1
        self.setCurrentIndex(index)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        event.ignore()  # scrolling the page must never change a setting


class _Quality(QtWidgets.QStackedWidget):
    """Megabits per second for a constant bitrate, or a quality step for the other modes; one config value."""

    edited = QtCore.pyqtSignal()
    _STEPS = [("medium", "Medium"), ("high", "High"), ("very_high", "Very high"), ("ultra", "Ultra")]

    def __init__(self) -> None:
        super().__init__()
        self.rate = Decimal()
        self.rate.setRange(1.0, 400.0)
        self.rate.setDecimals(1)
        self.rate.setSuffix(" Mbit/s")
        self.step = Choice(self._STEPS)
        self.addWidget(self.rate)
        self.addWidget(self.step)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        self.rate.valueChanged.connect(self.edited)
        self.step.currentIndexChanged.connect(self.edited)

    def set_mode(self, mode: str) -> None:
        self.setCurrentIndex(0 if mode == "cbr" else 1)

    def value(self) -> str:
        return str(round(self.rate.value() * 1000)) if self.currentIndex() == 0 else self.step.value()

    def set_value(self, value: str) -> None:
        try:
            self.rate.setValue(float(value) / 1000)
            self.step.set_value("very_high")
        except ValueError:
            self.rate.setValue(20.0)
            self.step.set_value(value)


@dataclass
class _Binding:
    section: str
    key: str
    widget: Any
    kind: str  # toggle | spin | dspin | choice | line
    fallback: str = ""


class SettingsPage(QtWidgets.QWidget):
    save_requested = QtCore.pyqtSignal()
    notify = QtCore.pyqtSignal(str, str)  # message, kind
    dirty_changed = QtCore.pyqtSignal(bool)
    cleanup_requested = QtCore.pyqtSignal()
    diagnostics_requested = QtCore.pyqtSignal()

    #: The clips of a game, newest first. The window knows the library and sets this.
    clips_of: Callable[[str], list[dict[str, Any]]] = staticmethod(lambda _game: [])

    def __init__(self, art: GameArt, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._art = art
        self._cfg: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self._bindings: list[_Binding] = []
        self._shortcut_rows: dict[str, ShortcutRow] = {}
        self._watchers: list[dict[str, Any]] = []
        self._hotkey_states: dict[str, HotkeyState] = {}
        self._hotkey_applied: dict[str, str] = {}
        self._hotkey_global = False
        self._loading = False
        self._dirty = False
        self._games_worker: _GamesWorker | None = None

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 26, 0, 0)
        root.setSpacing(0)
        self._body = QtWidgets.QHBoxLayout()
        self._body.setSpacing(48)

        side = QtWidgets.QVBoxLayout()
        side.setSpacing(2)
        title = QtWidgets.QLabel("Settings")
        title.setObjectName("pageTitle")
        side.addWidget(title)
        side.addSpacing(18)
        self._nav_group = QtWidgets.QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._stack = QtWidgets.QStackedWidget()
        builders = {
            "general": self._build_general,
            "capture": self._build_capture,
            "library": self._build_library,
            "autoclip": self._build_autoclip,
            "overlay": self._build_overlay,
            "shortcuts": self._build_shortcuts,
        }
        for index, (key, label) in enumerate(SECTIONS):
            button = QtWidgets.QPushButton(label)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedWidth(190)
            self._nav_group.addButton(button, index)
            side.addWidget(button)
            self._stack.addWidget(builders[key]())
        side.addStretch()
        about = QtWidgets.QLabel(f"Clipz {__version__}")
        about.setObjectName("settingHint")
        about.setIndent(14)  # in line with the buttons above it
        diagnostics = QtWidgets.QPushButton("Diagnostics")
        diagnostics.setObjectName("navButton")
        diagnostics.setFixedWidth(190)
        diagnostics.setCursor(Qt.CursorShape.PointingHandCursor)
        diagnostics.clicked.connect(self.diagnostics_requested)
        side.addWidget(diagnostics)
        side.addWidget(about)
        side.addSpacing(24)
        self._nav_group.idClicked.connect(self._stack.setCurrentIndex)
        self._nav_group.button(0).setChecked(True)
        self._body.addLayout(side)
        self._body.addWidget(self._stack, 1)
        root.addLayout(self._body, 1)

        self.footer = QtWidgets.QFrame()
        self.footer.setObjectName("footerBar")
        self._footer_row = QtWidgets.QHBoxLayout(self.footer)
        self._footer_row.setSpacing(10)
        self.dirty_label = QtWidgets.QLabel("You have unsaved changes")
        self.dirty_label.setObjectName("settingTitle")
        self.revert_button = QtWidgets.QPushButton("Undo changes")
        self.revert_button.clicked.connect(lambda: self.load(self._cfg))
        self.save_button = QtWidgets.QPushButton("Save changes")
        self.save_button.setProperty("primary", "true")
        self.save_button.clicked.connect(self.save_requested)
        self._footer_row.addWidget(self.dirty_label)
        self._footer_row.addStretch()
        self._footer_row.addWidget(self.revert_button)
        self._footer_row.addWidget(self.save_button)
        root.addWidget(self.footer)
        self._set_dirty(False)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        margin = edge(self.width())
        self._body.setContentsMargins(margin, 0, 0, 0)
        self._footer_row.setContentsMargins(margin, 12, margin, 12)
        super().resizeEvent(event)

    def show_section(self, key: str) -> None:
        for index, (name, _label) in enumerate(SECTIONS):
            if name == key:
                button = self._nav_group.button(index)
                button.setChecked(True)
                self._stack.setCurrentIndex(index)
                if self.window().focusWidget() in self._nav_group.buttons():
                    button.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)  # the ring goes along

    # ------------------------------------------------------------------ building blocks

    @staticmethod
    def _pane(*cards: QtWidgets.QWidget) -> QtWidgets.QScrollArea:
        area = QtWidgets.QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QtWidgets.QWidget()
        outer = QtWidgets.QHBoxLayout(host)
        outer.setContentsMargins(0, 0, 40, 0)
        column = QtWidgets.QWidget()
        column.setMaximumWidth(820)  # a control must stay near the words it belongs to
        layout = QtWidgets.QVBoxLayout(column)
        layout.setContentsMargins(0, 6, 0, 40)
        layout.setSpacing(26)
        for card in cards:
            layout.addWidget(card)
        layout.addStretch()
        outer.addWidget(column, 100)
        outer.addStretch(1)
        area.setWidget(host)
        return area

    def _bind(self, section: str, key: str, widget: Any, kind: str, fallback: str = "") -> None:
        self._bindings.append(_Binding(section, key, widget, kind, fallback))
        if kind == "toggle":
            widget.toggled.connect(self._on_edited)
        elif kind in {"spin", "dspin"}:
            widget.valueChanged.connect(self._on_edited)
        elif kind == "choice":
            changed = widget.edited if isinstance(widget, _Quality) else widget.currentTextChanged
            changed.connect(self._on_edited)
        else:
            widget.textChanged.connect(self._on_edited)

    def _toggle(self, section: str, key: str) -> ToggleSwitch:
        widget = ToggleSwitch()
        self._bind(section, key, widget, "toggle")
        return widget

    def _spin(self, section: str, key: str, low: int, high: int, suffix: str = "") -> QtWidgets.QSpinBox:
        widget = Number()
        widget.setRange(low, high)
        widget.setSuffix(suffix)
        self._bind(section, key, widget, "spin")
        return widget

    def _dspin(self, section: str, key: str, low: float, high: float, decimals: int = 1, suffix: str = "") -> QtWidgets.QDoubleSpinBox:
        widget = Decimal()
        widget.setRange(low, high)
        widget.setDecimals(decimals)
        widget.setSuffix(suffix)
        self._bind(section, key, widget, "dspin")
        return widget

    def _choice(
        self, section: str, key: str, options: list[tuple[str, str]], *, editable: bool = False, fallback: str = ""
    ) -> Choice:
        widget = Choice(options, editable=editable)
        self._bind(section, key, widget, "choice", fallback)
        return widget

    def _line(self, section: str, key: str, placeholder: str = "", fallback: str = "") -> QtWidgets.QLineEdit:
        widget = QtWidgets.QLineEdit()
        widget.setPlaceholderText(placeholder)
        self._bind(section, key, widget, "line", fallback)
        return widget

    @staticmethod
    def _wide_row(title: str, hint: str, *controls: QtWidgets.QWidget) -> QtWidgets.QWidget:
        """A setting whose control needs the whole width, such as a folder."""
        row = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(row)
        column.setContentsMargins(0, 13, 0, 15)
        column.setSpacing(3)
        name = QtWidgets.QLabel(title)
        name.setObjectName("settingTitle")
        words = QtWidgets.QLabel(hint)
        words.setObjectName("settingHint")
        words.setWordWrap(True)
        column.addWidget(name)
        column.addWidget(words)
        column.addSpacing(7)
        line = QtWidgets.QHBoxLayout()
        line.setSpacing(8)
        for index, control in enumerate(controls):
            line.addWidget(control, 1 if index == 0 else 0)
        column.addLayout(line)
        return row

    def _browse_dir(self, line: QtWidgets.QLineEdit, caption: str) -> None:
        current = line.text().strip() or str(Path.home())
        start = str(expand_path(current)) if expand_path(current).exists() else str(Path.home())
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, caption, start)
        if chosen:
            line.setText(chosen)

    @staticmethod
    def _note(text: str) -> QtWidgets.QLabel:
        note = QtWidgets.QLabel(text)
        note.setObjectName("mutedText")
        note.setWordWrap(True)
        return note

    # ------------------------------------------------------------------ general

    def _build_general(self) -> QtWidgets.QWidget:
        tray = "menu bar" if IS_MACOS else "system tray"
        startup = SettingsCard("Starting and closing")
        startup.add_row(
            setting_row(
                "Turn on the replay buffer when Clipz opens",
                "Recording and auto-clipping begin by themselves, so there is always something to save.",
                self._toggle("general", "autostart_replay"),
            )
        )
        self.s_login = ToggleSwitch()
        self.s_login.toggled.connect(self._on_edited)
        startup.add_row(
            setting_row(
                "Open Clipz when I log in",
                f"It starts quietly in the {tray}, with hotkeys and auto-clipping ready.",
                self.s_login,
            )
        )
        startup.add_row(
            setting_row(
                "Start without showing the window",
                f"Clipz goes straight to the {tray}.",
                self._toggle("general", "start_minimized"),
            )
        )
        startup.add_row(
            setting_row(
                "Keep running when I close the window",
                f"The replay buffer, auto-clips and hotkeys keep working. To quit, use the icon in the {tray}.",
                self._toggle("general", "close_to_tray"),
            )
        )
        browsing = SettingsCard("Browsing")
        browsing.add_row(
            setting_row(
                "Play previews while browsing",
                "Clips play silently when you point at them, and the big one at the top plays by itself.",
                self._toggle("ui", "previews"),
            )
        )
        browsing.add_row(
            setting_row(
                "Go on to the next clip",
                "When a clip ends, the next one from the same session starts after a few seconds.",
                self._toggle("ui", "autoplay_next"),
            )
        )
        browsing.add_row(
            setting_row(
                "Animations",
                "Turn this off for a calmer window. Clipz also follows your system's own setting.",
                self._toggle("ui", "animations"),
            )
        )
        alerts = SettingsCard("Notifications")
        alerts.add_row(
            setting_row(
                "Show desktop notifications",
                "When a clip, screenshot or bookmark is saved.",
                self._toggle("general", "notify"),
            )
        )
        return self._pane(startup, browsing, alerts)

    # ------------------------------------------------------------------ recording

    def _build_capture(self) -> QtWidgets.QWidget:
        buffer = SettingsCard("Replay buffer", "Clipz always remembers the last moments of play, ready to be saved.")
        buffer.add_row(
            setting_row(
                "Remember the last",
                "This is how long a clip is when you press Save clip.",
                self._spin("recorder", "replay_seconds", 5, 1800, " seconds"),
                control_width=_FIELD,
            )
        )
        if _IS_LINUX:
            buffer.add_row(
                setting_row(
                    "Keep the buffer in",
                    "Memory is fastest and spares your drive. The disk allows very long buffers.",
                    self._choice("recorder", "replay_storage", [("ram", "Memory"), ("disk", "Disk")]),
                    control_width=_FIELD,
                )
            )
        self.s_eco = self._toggle("recorder", "only_record_when_gaming")
        buffer.add_row(
            setting_row(
                "Only record while a game is running",
                "Nothing is recorded on the desktop, which saves power. Clipz must recognise the game for this.",
                self.s_eco,
            )
        )

        picture = SettingsCard("Picture")
        if _IS_LINUX:
            self.s_target = self._choice("recorder", "capture_target", self._screens(), editable=True)
            picture.add_row(setting_row("What to record", "", self.s_target, control_width=_FIELD))
        if IS_MACOS:
            displays = [("screen", "Main display"), ("2", "Second display"), ("3", "Third display")]
            picture.add_row(setting_row("What to record", "", self._choice("recorder", "capture_target", displays), control_width=_FIELD))
        picture.add_row(
            setting_row(
                "Resolution",
                "",
                self._choice(
                    "recorder",
                    "resolution",
                    [
                        ("0x0", "Same as the screen"),
                        ("1280x720", "1280 × 720"),
                        ("1920x1080", "1920 × 1080"),
                        ("2560x1440", "2560 × 1440"),
                        ("3840x2160", "3840 × 2160"),
                    ],
                ),
                control_width=_FIELD,
            )
        )
        picture.add_row(
            setting_row(
                "Frames per second", "", self._spin("recorder", "fps", 15, 240, " fps"), control_width=_FIELD
            )
        )
        self.s_quality = _Quality()
        self._bind("recorder", "quality", self.s_quality, "choice")
        picture.add_row(
            setting_row(
                "Quality",
                "Higher looks better and makes bigger files. 20 Mbit/s suits 1080p at 60 fps.",
                self.s_quality,
                control_width=_FIELD,
            )
        )
        picture.add_row(
            setting_row(
                "GPU Eco mode",
                "Automatic does no work while the picture stands still, where your computer can do that. Maximum savings also records at most 30 frames per second.",
                self._choice(
                    "recorder",
                    "gpu_eco_mode",
                    [("auto", "Automatic (recommended)"), ("eco", "Maximum GPU savings"), ("quality", "Maximum quality")],
                    fallback="auto",
                ),
                control_width=_FIELD,
            )
        )
        picture.add_row(setting_row("Record the mouse pointer", "", self._toggle("recorder", "capture_cursor")))

        sound = SettingsCard("Sound", "Each source is saved as its own track, so you can remove your voice later.")
        self.s_audio_system = ToggleSwitch()
        self.s_audio_system.toggled.connect(self._on_edited)
        self.s_audio_mic = ToggleSwitch()
        self.s_audio_mic.toggled.connect(self._on_edited)
        sound.add_row(setting_row("Game sound", "Everything you hear.", self.s_audio_system))
        sound.add_row(setting_row("Microphone", "Your voice, on a separate track.", self.s_audio_mic))
        for row in self._sound_device_rows():
            sound.add_row(row)

        note = self._note("When you save changes here, the replay buffer restarts by itself to use them.")
        return self._pane(buffer, picture, sound, self._encoding_card(), note)

    @staticmethod
    def _screens() -> list[tuple[str, str]]:
        options = [("screen", "The first screen")]
        for screen in QtGui.QGuiApplication.screens():
            size = screen.size() * screen.devicePixelRatio()
            options.append((screen.name(), f"{screen.name()} ({size.width()} × {size.height()})"))
        return [*options, ("portal", "Ask me what to share"), ("focused", "The window in front (X11)")]

    def _encoding_card(self) -> SettingsCard:
        card = SettingsCard("Files and encoding", "The defaults play everywhere. Change them only if you need to.")
        if _IS_LINUX:
            card.add_row(
                setting_row(
                    "Video format",
                    "HEVC and AV1 make smaller files if your graphics card and player support them.",
                    self._choice(
                        "recorder",
                        "codec",
                        [("h264", "H.264"), ("hevc", "HEVC"), ("av1", "AV1"), ("auto", "Choose for me")],
                    ),
                    control_width=_FIELD,
                )
            )
            card.add_row(
                setting_row(
                    "File type",
                    "",
                    self._choice("recorder", "container", [("mp4", "MP4"), ("mkv", "MKV")]),
                    control_width=_FIELD,
                )
            )
            self.s_bitrate_mode = self._choice(
                "recorder",
                "bitrate_mode",
                [("cbr", "Constant bitrate"), ("vbr", "Variable bitrate"), ("qp", "Constant quality")],
            )
            self.s_bitrate_mode.currentIndexChanged.connect(
                lambda _index: self.s_quality.set_mode(self.s_bitrate_mode.value())
            )
            card.add_row(
                setting_row(
                    "Quality is set by",
                    "A constant bitrate keeps the memory the buffer needs predictable.",
                    self.s_bitrate_mode,
                    control_width=_FIELD,
                )
            )
        if IS_WINDOWS:
            card.add_row(
                setting_row(
                    "Screen capture",
                    "The fast way uses your graphics card. Try the compatible one if clips come out black.",
                    self._choice(
                        "recorder",
                        "capture_method",
                        [("auto", "Choose for me"), ("ddagrab", "Fast"), ("gdigrab", "Compatible")],
                    ),
                    control_width=_FIELD,
                )
            )
        card.add_row(
            setting_row(
                "Sound format",
                "",
                self._choice("recorder", "audio_codec", [("aac", "AAC"), ("opus", "Opus")]),
                control_width=_FIELD,
            )
        )
        card.add_row(
            setting_row(
                "Sound quality",
                "",
                self._spin("recorder", "audio_bitrate_kbps", 32, 512, " kbit/s"),
                control_width=_FIELD,
            )
        )
        return card

    def _sound_device_rows(self) -> list[QtWidgets.QWidget]:
        if IS_MACOS:
            return self._mac_sound_rows()
        if not IS_WINDOWS:
            return []
        self.s_win_system_audio = self._choice(
            "recorder", "windows_system_audio", [("auto", "Find it for me"), ("none", "None")], editable=True
        )
        self.s_win_mic = self._choice("recorder", "windows_mic_device", [("", "None")], editable=True)
        detect = QtWidgets.QPushButton("Look for devices")
        detect.clicked.connect(self._detect_audio_devices)
        return [
            setting_row(
                "Where game sound comes from",
                "Windows needs a loopback device such as Stereo Mix or virtual-audio-capturer.",
                self.s_win_system_audio,
                control_width=260,
            ),
            setting_row("Which microphone", "", self.s_win_mic, control_width=260),
            setting_row("Sound devices", "Fills the two lists above with what Windows reports.", detect),
        ]

    def _mac_sound_rows(self) -> list[QtWidgets.QWidget]:
        self.s_mac_mic = self._choice("recorder", "mac_mic_device", [_MAC_MIC], editable=True)
        detect = QtWidgets.QPushButton("Look for microphones")
        detect.clicked.connect(self._detect_audio_devices)
        return [
            setting_row("Which microphone", "", self.s_mac_mic, control_width=260),
            setting_row("Other microphones", "Fills the list above with what macOS reports.", detect),
        ]

    def _detect_audio_devices(self) -> None:
        from ..ffbuffer import list_avfoundation_audio_devices, list_dshow_audio_devices

        devices = list_avfoundation_audio_devices() if IS_MACOS else list_dshow_audio_devices()
        if not devices:
            self.notify.emit("Your system reported no sound devices that can be recorded.", "error")
            return
        found = [(name, name) for name in devices]
        if IS_MACOS:
            boxes = [(self.s_mac_mic, [_MAC_MIC])]
        else:
            boxes = [
                (self.s_win_system_audio, [("auto", "Find it for me"), ("none", "None")]),
                (self.s_win_mic, [("", "None")]),
            ]
        for box, fixed in boxes:
            current = box.value()
            box.blockSignals(True)
            box.set_options([*fixed, *found])
            box.set_value(current)
            box.blockSignals(False)
        self.notify.emit(f"Found {len(devices)} sound device{'s' if len(devices) != 1 else ''}.", "success")

    # ------------------------------------------------------------------ library

    def _build_library(self) -> QtWidgets.QWidget:
        files = SettingsCard("Where clips are saved")
        default = str(DEFAULT_CONFIG["general"]["clips_dir"])
        self.s_clips_dir = self._line("general", "clips_dir", default, default)
        browse = QtWidgets.QPushButton("Choose folder")
        browse.clicked.connect(lambda: self._browse_dir(self.s_clips_dir, "Choose where clips are saved"))
        files.add_row(self._wide_row("Clips folder", "New clips go here. Clips you already have stay where they are.", self.s_clips_dir, browse))
        files.add_row(
            setting_row(
                "Give every game its own folder",
                "For example Clipz/Counter-Strike_2.",
                self._toggle("general", "organize_by_game"),
            )
        )
        storage = SettingsCard("Storage")
        storage.add_row(
            setting_row(
                "Use at most",
                "",
                self._dspin("general", "max_storage_gb", 1.0, 2000.0, 0, " GB"),
                control_width=_FIELD,
            )
        )
        storage.add_row(
            setting_row(
                "Delete the oldest clips when it is full",
                "Favorites are always kept.",
                self._toggle("general", "auto_cleanup"),
            )
        )
        cleanup = QtWidgets.QPushButton("Clean up now")
        cleanup.clicked.connect(self.cleanup_requested)
        storage.add_row(
            setting_row(
                "Make room now",
                "Deletes the oldest clips until everything fits. Favorites stay.",
                cleanup,
            )
        )
        return self._pane(files, storage)

    # ------------------------------------------------------------------ auto-clipping

    def _build_autoclip(self) -> QtWidgets.QWidget:
        engine = SettingsCard(
            "Auto-clipping",
            "Clipz notices which game you play and saves a clip of the plays you choose for it. The replay buffer must be on.",
        )
        engine.add_row(setting_row("Clip my plays", "Turns everything on this page on or off.", self._toggle("autoclip", "enabled")))
        engine.add_row(
            setting_row(
                "Start before the play",
                "How much of the game comes before the first play.",
                self._spin("autoclip", "seconds_before", 2, 300, " seconds"),
                control_width=_FIELD,
            )
        )
        engine.add_row(
            setting_row(
                "Keep recording after it",
                "So the clip also has what happens next. A play that follows quickly lands in the same clip.",
                self._spin("autoclip", "post_event_delay_seconds", 0, 300, " seconds"),
                control_width=_FIELD,
            )
        )

        self.rules = GameRules(self._art)
        self.rules.edited.connect(self._on_edited)
        self.rules.teach_requested.connect(self._teach)
        self.rules.set_up_requested.connect(self._install_game)
        self.rules.look_again_requested.connect(self.refresh_games)
        self.rules.revealed.connect(self._reveal)

        finding = SettingsCard("Finding games", "Clipz looks through your game libraries on every drive.")
        finding.add_row(
            setting_row(
                "Set up games by themselves",
                "Puts the small file that some games need into their folder, also after you install a new one.",
                self._toggle("autoclip", "auto_install_game_configs"),
            )
        )
        self.s_extra_libraries = QtWidgets.QLineEdit()
        self.s_extra_libraries.setPlaceholderText(
            "D:\\SteamLibrary" if IS_WINDOWS else "/Volumes/Games/SteamLibrary" if IS_MACOS else "/mnt/games/SteamLibrary"
        )
        self.s_extra_libraries.textChanged.connect(self._on_edited)
        finding.add_row(
            self._wide_row(
                "More Steam library folders",
                "Only needed if a game is missing above. Put a comma between folders.",
                self.s_extra_libraries,
            )
        )

        logs = SettingsCard("Game logs", "Clips when a line you choose appears in a log file, for games that write one.")
        self.watchers_list = QtWidgets.QListWidget()
        self.watchers_list.setMinimumHeight(110)
        self.watchers_list.itemDoubleClicked.connect(lambda _item: self._edit_watcher())
        self.watchers_list.itemChanged.connect(self._on_watcher_checked)
        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(8)
        add = QtWidgets.QPushButton("Add a log")
        edit = QtWidgets.QPushButton("Edit")
        remove = QtWidgets.QPushButton("Remove")
        remove.setProperty("danger", "true")
        add.clicked.connect(self._add_watcher)
        edit.clicked.connect(self._edit_watcher)
        remove.clicked.connect(self._remove_watcher)
        actions.addWidget(add)
        actions.addWidget(edit)
        actions.addWidget(remove)
        actions.addStretch()
        wrapper = QtWidgets.QWidget()
        wrapper_layout = QtWidgets.QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(0, 10, 0, 14)
        wrapper_layout.setSpacing(10)
        wrapper_layout.addWidget(self.watchers_list)
        wrapper_layout.addLayout(actions)
        logs.add_row(wrapper)
        logs.add_row(
            setting_row(
                "Wait between clips",
                "A log line or a loud moment within this time of the last clip is skipped.",
                self._spin("autoclip", "cooldown_seconds", 0, 3600, " seconds"),
                control_width=_FIELD,
            )
        )

        cards: list[QtWidgets.QWidget] = [engine, self.rules, finding, logs]
        if LOUD_WORKS_HERE:
            cards.append(self._loud_card())
        cards.append(self._listener_card())
        self._autoclip_pane = self._pane(*cards)
        return self._autoclip_pane

    def _loud_card(self) -> SettingsCard:
        card = SettingsCard("Loud moments", "Clips when your microphone suddenly gets loud. You can also turn this on for single games above.")
        card.add_row(
            setting_row(
                "In every game",
                "The sound is only measured. Nothing extra is recorded.",
                self._toggle("autoclip", "audio_spike_enabled"),
            )
        )
        card.add_row(
            setting_row(
                "How loud",
                "The closer to 0, the louder it has to be.",
                self._dspin("autoclip", "audio_spike_threshold_db", -120.0, 0.0, 1, " dB"),
                control_width=_FIELD,
            )
        )
        card.add_row(
            setting_row(
                "For at least",
                "",
                self._spin("autoclip", "audio_spike_duration_ms", 50, 30000, " ms"),
                control_width=_FIELD,
            )
        )
        card.add_row(
            setting_row(
                "Listen to",
                "Type the name of another PipeWire source to use that instead.",
                self._choice(
                    "autoclip",
                    "audio_spike_source",
                    [("@DEFAULT_AUDIO_SOURCE@", "My microphone")],
                    editable=True,
                ),
                control_width=260,
            )
        )
        card.add_row(
            setting_row(
                "Name these clips",
                "",
                self._line("autoclip", "audio_spike_label", "AudioSpike", "AudioSpike"),
                control_width=_FIELD,
            )
        )
        return card

    def _listener_card(self) -> SettingsCard:
        card = SettingsCard("Connection to games", "Games report highlights to this address on your own computer. Nothing leaves it.")
        card.add_row(setting_row("Listen for games", "", self._toggle("autoclip", "gsi_enabled")))
        card.add_row(
            setting_row(
                "Address", "", self._line("autoclip", "gsi_host", "127.0.0.1", "127.0.0.1"), control_width=_FIELD
            )
        )
        card.add_row(setting_row("Port", "", self._spin("autoclip", "gsi_port", 1, 65535), control_width=_FIELD))
        return card

    # ------------------------------------------------------------------ overlay and hotkeys

    def _build_overlay(self) -> QtWidgets.QWidget:
        card = SettingsCard(
            "Overlay",
            "Opens over your game to save, record and watch clips without leaving it. "
            "Clipz draws it as its own window and never touches the game.",
        )
        self.overlay_key = setting_row("Hotkey", "", QtWidgets.QPushButton("Change"))
        self.overlay_key.findChild(QtWidgets.QPushButton).clicked.connect(lambda: self.show_section("shortcuts"))
        card.add_row(self.overlay_key)
        card.add_row(
            setting_row(
                "Remind me of the hotkey when a game starts",
                "",
                self._toggle("overlay", "show_game_hint"),
            )
        )
        card.add_row(
            setting_row(
                "Tell me when a highlight is clipped",
                "A short message over the game.",
                self._toggle("overlay", "show_auto_clip_events"),
            )
        )
        card.add_row(
            setting_row(
                "Show messages in the",
                "",
                self._choice(
                    "overlay",
                    "corner",
                    [
                        ("top-left", "Top left corner"),
                        ("top-right", "Top right corner"),
                        ("bottom-left", "Bottom left corner"),
                        ("bottom-right", "Bottom right corner"),
                    ],
                ),
                control_width=_FIELD,
            )
        )
        note = self._note(
            "Games in exclusive full screen can cover the overlay. Choose borderless or windowed full screen in the game."
            if IS_WINDOWS
            else "If a game covers the overlay, switch the game to borderless or windowed full screen."
        )
        return self._pane(card, note)

    def _build_shortcuts(self) -> QtWidgets.QWidget:
        system = SettingsCard("Hotkeys in games")
        self.s_global = ToggleSwitch()
        self.s_global.toggled.connect(self._on_edited)
        self.s_global.toggled.connect(lambda _on: self._refresh_shortcut_rows())
        row = setting_row("Use my hotkeys everywhere", "", self.s_global)
        self.hotkey_summary = row.hint_label  # type: ignore[attr-defined]
        system.add_row(row)

        keys = SettingsCard(
            "Keys",
            "Click a field and press the keys you want. To work in games they need Ctrl, Alt or "
            f"{'Cmd' if IS_MACOS else 'the Windows key' if IS_WINDOWS else 'Meta'}, or must be a function key.",
        )
        defaults = DEFAULT_CONFIG["shortcuts"]
        for action, label in SHORTCUT_LABELS.items():
            shortcut_row = ShortcutRow(action, label)
            shortcut_row.set_sequence(str(defaults.get(action, "")))
            shortcut_row.changed.connect(self._on_edited)
            shortcut_row.changed.connect(self._refresh_shortcut_rows)
            self._shortcut_rows[action] = shortcut_row
            keys.add_row(shortcut_row)
        reset_row = QtWidgets.QWidget()
        reset_layout = QtWidgets.QHBoxLayout(reset_row)
        reset_layout.setContentsMargins(0, 14, 0, 12)
        reset = QtWidgets.QPushButton("Use the standard keys")
        reset.clicked.connect(self._reset_shortcuts)
        reset_layout.addWidget(reset)
        reset_layout.addStretch()
        keys.add_row(reset_row)
        return self._pane(system, keys)

    # ------------------------------------------------------------------ state

    def _on_edited(self, *_args: Any) -> None:
        if not self._loading:
            self._set_dirty(True)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self.footer.setVisible(dirty)
        self.save_button.setEnabled(dirty)
        self.revert_button.setEnabled(dirty)
        self.dirty_changed.emit(dirty)

    def is_dirty(self) -> bool:
        return self._dirty

    def mark_clean(self) -> None:
        self._set_dirty(False)

    @staticmethod
    def _read(binding: _Binding) -> Any:
        widget = binding.widget
        if binding.kind == "toggle":
            return widget.isChecked()
        if binding.kind in {"spin", "dspin", "choice"}:
            return widget.value()
        return widget.text().strip() or binding.fallback

    @staticmethod
    def _write(binding: _Binding, value: Any) -> None:
        widget = binding.widget
        if binding.kind == "toggle":
            widget.setChecked(bool(value))
        elif binding.kind == "spin":
            widget.setValue(int(value))
        elif binding.kind == "dspin":
            widget.setValue(float(value))
        elif binding.kind == "choice":
            widget.set_value(str(value))
        else:
            widget.setText(str(value))

    def load(self, cfg: dict[str, Any]) -> None:
        """Populate every control from `cfg`."""
        self._loading = True
        try:
            self._cfg = copy.deepcopy(cfg)
            for binding in self._bindings:
                value = cfg.get(binding.section, {}).get(binding.key)
                if value is None:
                    value = DEFAULT_CONFIG.get(binding.section, {}).get(binding.key, binding.fallback)
                self._write(binding, value)
            self.s_quality.set_mode(str(cfg.get("recorder", {}).get("bitrate_mode", "cbr")) if _IS_LINUX else "cbr")
            tracks = [str(t) for t in cfg.get("recorder", {}).get("audio_tracks", [])]
            self.s_audio_system.setChecked("default_output" in tracks)
            self.s_audio_mic.setChecked("default_input" in tracks)
            self.s_login.setChecked(autostart.is_enabled())

            configured = cfg.get("shortcuts", {})
            for action, row in self._shortcut_rows.items():
                row.set_sequence(str(configured.get(action, DEFAULT_CONFIG["shortcuts"].get(action, ""))))
            self.s_global.setChecked(bool(configured.get("global_enabled", False)))

            self._watchers = copy.deepcopy(cfg.get("autoclip", {}).get("log_watchers", []))
            self._refresh_watchers()
            self.rules.load(self._cfg)
            self.s_extra_libraries.setText(", ".join(str(p) for p in cfg.get("autoclip", {}).get("extra_steam_libraries", [])))
            self._refresh_shortcut_rows()
        finally:
            self._loading = False
        self._set_dirty(False)

    def collect(self) -> dict[str, Any]:
        """The loaded config with every edited control written back."""
        cfg = copy.deepcopy(self._cfg)
        for binding in self._bindings:
            value, section = self._read(binding), cfg.setdefault(binding.section, {})
            if binding.key in section or value != binding.fallback:  # a setting nobody touched stays out of the file
                section[binding.key] = value
        tracks = [t for t in cfg["recorder"].get("audio_tracks", []) if t not in {"default_output", "default_input"}]
        if self.s_audio_system.isChecked():
            tracks.insert(0, "default_output")
        if self.s_audio_mic.isChecked():
            tracks.insert(1 if self.s_audio_system.isChecked() else 0, "default_input")
        cfg["recorder"]["audio_tracks"] = tracks
        cfg["autoclip"]["log_watchers"] = copy.deepcopy(self._watchers)
        cfg["autoclip"]["extra_steam_libraries"] = [
            part.strip() for part in self.s_extra_libraries.text().split(",") if part.strip()
        ]
        self.rules.store(cfg)
        cfg["shortcuts"] = {
            **{action: row.sequence() for action, row in self._shortcut_rows.items()},
            "global_enabled": self.s_global.isChecked(),
        }
        return cfg

    def login_autostart_enabled(self) -> bool:
        return self.s_login.isChecked()

    def validate(self) -> tuple[str, str] | None:
        """(title, message) describing the first problem, or None when the settings can be saved."""
        used: dict[str, str] = {}
        for action, row in self._shortcut_rows.items():
            sequence = row.sequence()
            if not sequence:
                continue
            if sequence in used:
                return (
                    "Two actions share a hotkey",
                    f"{sequence} is set for both “{SHORTCUT_LABELS[used[sequence]]}” and "
                    f"“{SHORTCUT_LABELS[action]}”. Change or clear one of them.",
                )
            used[sequence] = action
        return None

    # ------------------------------------------------------------------ hotkeys

    def _reset_shortcuts(self) -> None:
        defaults = DEFAULT_CONFIG["shortcuts"]
        for action, row in self._shortcut_rows.items():
            row.set_sequence(str(defaults.get(action, "")))
        self._on_edited()
        self._refresh_shortcut_rows()

    def update_hotkeys(self, summary: str, states: dict[str, HotkeyState], applied: dict[str, str], enabled: bool) -> None:
        """Called by the window whenever the desktop reports the outcome of registering hotkeys."""
        self._hotkey_states = dict(states)
        self._hotkey_applied = dict(applied)
        self._hotkey_global = enabled
        self.hotkey_summary.setText(summary)
        self.hotkey_summary.setVisible(bool(summary))
        self._refresh_shortcut_rows()

    def _refresh_shortcut_rows(self, *_args: Any) -> None:
        enabled = self.s_global.isChecked()
        for action, row in self._shortcut_rows.items():
            sequence = row.sequence()
            if action == "toggle_overlay" and hasattr(self, "overlay_key"):
                self.overlay_key.hint_label.setText(  # type: ignore[attr-defined]
                    f"{sequence} opens the overlay and goes back to the game." if sequence else "No hotkey is set."
                )
                self.overlay_key.hint_label.setVisible(True)  # type: ignore[attr-defined]
            if not sequence:
                row.set_status("off", "Not set", "")
                continue
            if action == "open_settings":
                row.set_status("inapp", "Only in Clipz", "")
                continue
            problem = global_shortcut_problem(sequence)
            if problem:
                row.set_status("inapp", "Only in Clipz", problem, warn=True)
                continue
            if not enabled:
                row.set_status("inapp", "Only in Clipz", "")
                continue
            state = self._hotkey_states.get(action)
            applied = self._hotkey_applied.get(action, "")
            if state is None or not self._hotkey_global or applied != sequence:
                row.set_status("pending", "Works in games once you save", "")
                continue
            warning = global_shortcut_warning(sequence)
            if state.status == "active":
                row.set_status("active", "Works in games", warning or "", warn=bool(warning))
            elif state.status == "pending":
                row.set_status("pending", "Waiting", state.detail)
            elif state.status == "conflict":
                row.set_status("conflict", "Already used", state.detail, warn=True)
            elif state.status == "error":
                row.set_status("error", "Not working", state.detail, warn=True)
            else:
                row.set_status("inapp", "Only in Clipz", state.detail)

    # ------------------------------------------------------------------ games and logs

    def refresh_games(self) -> None:
        """Look for installed games in the background."""
        if self._games_worker is not None and self._games_worker.isRunning():
            return
        self._games_worker = _GamesWorker(self.collect(), self)
        self._games_worker.done.connect(self.rules.set_found)
        self._games_worker.start()

    def shutdown(self) -> None:
        if self._games_worker is not None:
            self._games_worker.wait(15000)

    def _install_game(self, status: Any) -> None:
        cfg = self.collect()
        try:
            integrations.install(status, str(cfg["autoclip"]["gsi_host"]), int(cfg["autoclip"]["gsi_port"]))
        except OSError as exc:
            QtWidgets.QMessageBox.warning(self, f"{status.name} could not be set up", str(exc))
            return
        self.notify.emit(f"{status.name} is set up. {status.integration.note}".strip(), "success")
        self.refresh_games()

    def show_game(self, game: str) -> None:
        """The rules of one game, opened."""
        self.show_section("autoclip")
        self.rules.show_game(game)

    def _reveal(self, row: QtWidgets.QWidget) -> None:
        """Bring a game that was just opened into view, its name first."""

        def scroll() -> None:
            page = self._autoclip_pane.widget()
            if page is None or not page.isAncestorOf(row):
                return
            bar, height = self._autoclip_pane.verticalScrollBar(), self._autoclip_pane.viewport().height()
            top = row.mapTo(page, QtCore.QPoint(0, 0)).y()
            if top < bar.value() or top + row.height() > bar.value() + height:
                bar.setValue(max(0, min(top - 24, top + row.height() + 24 - height) if row.height() + 48 < height else top - 24))

        QtCore.QTimer.singleShot(0, scroll)  # once the layout knows how tall the row has become

    def _teach(self, game: str, cue: Any) -> None:
        from .teach_dialog import TeachDialog

        clips = [clip for clip in self.clips_of(game) if Path(str(clip["filepath"])).is_file()]
        if not clips:
            self.notify.emit(f"Clipz needs a clip of {game} first. Save one in which a play can be seen, then come back.", "info")
            return
        dialog = TeachDialog(game, clips, self, cue=cue)
        if dialog.exec() == int(QtWidgets.QDialog.DialogCode.Accepted) and dialog.cue is not None:
            row = self.rules.row(game)
            if row is not None:
                row.add_cue(dialog.cue, replaces=cue)
        dialog.deleteLater()

    def _refresh_watchers(self) -> None:
        self.watchers_list.blockSignals(True)
        self.watchers_list.clear()
        for watcher in self._watchers:
            rules = len(watcher.get("rules", []))
            name = str(watcher.get("name") or "Unnamed log")
            item = QtWidgets.QListWidgetItem(f"{name}, {rules} rule{'s' if rules != 1 else ''}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if watcher.get("enabled", False) else Qt.CheckState.Unchecked)
            item.setToolTip(str(watcher.get("path") or "No log file is set"))
            self.watchers_list.addItem(item)
        self.watchers_list.blockSignals(False)

    def _on_watcher_checked(self, item: QtWidgets.QListWidgetItem) -> None:
        row = self.watchers_list.row(item)
        if 0 <= row < len(self._watchers):
            self._watchers[row]["enabled"] = item.checkState() == Qt.CheckState.Checked
            self._on_edited()

    def _selected_watcher(self) -> int | None:
        row = self.watchers_list.currentRow()
        return row if 0 <= row < len(self._watchers) else None

    def _add_watcher(self) -> None:
        dialog = WatcherDialog(self)
        if dialog.exec() == int(QtWidgets.QDialog.DialogCode.Accepted) and dialog.result_watcher:
            self._watchers.append(dialog.result_watcher)
            self._refresh_watchers()
            self.watchers_list.setCurrentRow(len(self._watchers) - 1)
            self._on_edited()

    def _edit_watcher(self) -> None:
        index = self._selected_watcher()
        if index is None:
            self.notify.emit("Choose a game log from the list first.", "info")
            return
        dialog = WatcherDialog(self, self._watchers[index])
        if dialog.exec() == int(QtWidgets.QDialog.DialogCode.Accepted) and dialog.result_watcher:
            self._watchers[index] = dialog.result_watcher
            self._refresh_watchers()
            self.watchers_list.setCurrentRow(index)
            self._on_edited()

    def _remove_watcher(self) -> None:
        index = self._selected_watcher()
        if index is None:
            self.notify.emit("Choose a game log from the list first.", "info")
            return
        self._watchers.pop(index)
        self._refresh_watchers()
        self._on_edited()
