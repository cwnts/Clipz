"""Settings page: grouped cards, a section list, live hotkey status and an unsaved-changes footer."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtWidgets

from .. import autostart
from .. import integrations
from ..config import DEFAULT_CONFIG, expand_path
from ..sysinfo import IS_WINDOWS
from ..global_shortcuts import (
    HOTKEY_LABELS,
    HotkeyState,
    global_shortcut_problem,
    global_shortcut_warning,
)
from . import icons
from .watcher_dialog import WatcherDialog
from .widgets import SettingsCard, ShortcutRow, ToggleSwitch, repolish, setting_row

Qt = QtCore.Qt

SHORTCUT_LABELS: dict[str, str] = {**HOTKEY_LABELS, "open_settings": "Open settings"}

_SECTIONS = [
    ("general", "General", "settings"),
    ("capture", "Capture", "video"),
    ("library", "Library", "drive"),
    ("autoclip", "Auto-clip", "bolt"),
    ("overlay", "Game bar", "gamepad"),
    ("shortcuts", "Shortcuts", "keyboard"),
]


class _GamesWorker(QtCore.QThread):
    """Scans Steam libraries off the UI thread (they can live on a sleeping external drive)."""

    done = QtCore.pyqtSignal(list)

    def __init__(self, cfg: dict[str, Any], parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg

    def run(self) -> None:
        try:
            results = integrations.detect(self._cfg)
        except Exception:  # noqa: BLE001 (a scan problem must not break the settings page)
            results = []
        self.done.emit(results)


@dataclass
class _Binding:
    section: str
    key: str
    widget: QtWidgets.QWidget
    kind: str  # toggle | spin | dspin | combo | line
    fallback: str = ""


class SettingsPage(QtWidgets.QWidget):
    save_requested = QtCore.pyqtSignal()
    notify = QtCore.pyqtSignal(str, str)  # message, kind
    dirty_changed = QtCore.pyqtSignal(bool)
    cleanup_requested = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._cfg: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self._bindings: list[_Binding] = []
        self._shortcut_rows: dict[str, ShortcutRow] = {}
        self._watchers: list[dict[str, Any]] = []
        self._hotkey_states: dict[str, HotkeyState] = {}
        self._hotkey_applied: dict[str, str] = {}
        self._hotkey_global = False
        self._loading = False
        self._dirty = False

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QtWidgets.QVBoxLayout()
        header.setContentsMargins(34, 28, 34, 14)
        header.setSpacing(3)
        title = QtWidgets.QLabel("Settings")
        title.setObjectName("pageTitle")
        subtitle = QtWidgets.QLabel("Tune capture, auto-clipping and hotkeys. Changes apply when you save.")
        subtitle.setObjectName("pageSubtitle")
        header.addWidget(title)
        header.addWidget(subtitle)
        root.addLayout(header)

        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(34, 4, 0, 0)
        body.setSpacing(22)
        nav = QtWidgets.QVBoxLayout()
        nav.setSpacing(4)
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
        for index, (key, label, glyph) in enumerate(_SECTIONS):
            button = QtWidgets.QPushButton(label)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setIcon(icons.icon(glyph, "#a3a3b0", 18, "#ffffff"))
            button.setIconSize(QtCore.QSize(18, 18))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedWidth(176)
            self._nav_group.addButton(button, index)
            nav.addWidget(button)
            self._stack.addWidget(builders[key]())
        nav.addStretch()
        self._nav_group.idClicked.connect(self._stack.setCurrentIndex)
        first = self._nav_group.button(0)
        if first:
            first.setChecked(True)
        body.addLayout(nav)
        body.addWidget(self._stack, 1)
        root.addLayout(body, 1)

        footer = QtWidgets.QFrame()
        footer.setObjectName("footerBar")
        bar = QtWidgets.QHBoxLayout(footer)
        bar.setContentsMargins(34, 12, 34, 12)
        bar.setSpacing(10)
        self.dirty_label = QtWidgets.QLabel("All changes saved")
        self.dirty_label.setObjectName("mutedText")
        self.revert_button = QtWidgets.QPushButton("Revert")
        self.revert_button.clicked.connect(lambda: self.load(self._cfg))
        self.save_button = QtWidgets.QPushButton("Save changes")
        self.save_button.setProperty("primary", "true")
        self.save_button.clicked.connect(self.save_requested)
        bar.addWidget(self.dirty_label)
        bar.addStretch()
        bar.addWidget(self.revert_button)
        bar.addWidget(self.save_button)
        root.addWidget(footer)
        self._set_dirty(False)

    # ------------------------------------------------------------------ building blocks

    def _pane(self, *cards: QtWidgets.QWidget) -> QtWidgets.QScrollArea:
        area = QtWidgets.QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        host = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(host)
        layout.setContentsMargins(0, 4, 34, 26)
        layout.setSpacing(16)
        for card in cards:
            layout.addWidget(card)
        layout.addStretch()
        area.setWidget(host)
        return area

    def _bind(self, section: str, key: str, widget: QtWidgets.QWidget, kind: str, fallback: str = "") -> None:
        self._bindings.append(_Binding(section, key, widget, kind, fallback))
        signal = {
            "toggle": "toggled",
            "spin": "valueChanged",
            "dspin": "valueChanged",
            "combo": "currentTextChanged",
            "line": "textChanged",
        }[kind]
        getattr(widget, signal).connect(self._on_edited)

    def _toggle(self, section: str, key: str) -> ToggleSwitch:
        widget = ToggleSwitch()
        self._bind(section, key, widget, "toggle")
        return widget

    def _spin(self, section: str, key: str, low: int, high: int, suffix: str = "") -> QtWidgets.QSpinBox:
        widget = QtWidgets.QSpinBox()
        widget.setRange(low, high)
        widget.setSuffix(suffix)
        widget.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        widget.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._bind(section, key, widget, "spin")
        return widget

    def _dspin(
        self, section: str, key: str, low: float, high: float, decimals: int = 1, suffix: str = ""
    ) -> QtWidgets.QDoubleSpinBox:
        widget = QtWidgets.QDoubleSpinBox()
        widget.setRange(low, high)
        widget.setDecimals(decimals)
        widget.setSuffix(suffix)
        self._bind(section, key, widget, "dspin")
        return widget

    def _combo(self, section: str, key: str, items: list[str], editable: bool = False) -> QtWidgets.QComboBox:
        widget = QtWidgets.QComboBox()
        widget.addItems(items)
        widget.setEditable(editable)
        self._bind(section, key, widget, "combo")
        return widget

    def _line(self, section: str, key: str, placeholder: str = "", fallback: str = "") -> QtWidgets.QLineEdit:
        widget = QtWidgets.QLineEdit()
        widget.setPlaceholderText(placeholder)
        self._bind(section, key, widget, "line", fallback)
        return widget

    @staticmethod
    def _path_row(line: QtWidgets.QLineEdit, browse: QtWidgets.QPushButton) -> QtWidgets.QWidget:
        host = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(line, 1)
        row.addWidget(browse)
        return host

    def _browse_dir(self, line: QtWidgets.QLineEdit, caption: str) -> None:
        current = line.text().strip() or str(Path.home())
        start = str(expand_path(current)) if expand_path(current).exists() else str(Path.home())
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, caption, start)
        if chosen:
            line.setText(chosen)

    # ------------------------------------------------------------------ panes

    def _build_general(self) -> QtWidgets.QWidget:
        startup = SettingsCard("Startup & behavior", "How Clipz starts and what happens when you close it.", "power")
        startup.add_row(
            setting_row(
                "Start the replay buffer when Clipz opens",
                "Recording and auto-clipping begin automatically. No need to press Start every time.",
                self._toggle("general", "autostart_replay"),
            )
        )
        self.s_login = ToggleSwitch()
        self.s_login.toggled.connect(self._on_edited)
        startup.add_row(
            setting_row(
                "Launch Clipz when I log in",
                "Starts minimized in the system tray so hotkeys and auto-clipping are always ready.",
                self.s_login,
            )
        )
        startup.add_row(
            setting_row(
                "Start minimized to the tray",
                "Open straight into the background instead of showing the window.",
                self._toggle("general", "start_minimized"),
            )
        )
        startup.add_row(
            setting_row(
                "Keep running in the tray when closed",
                "Closing the window hides it; replay, auto-clips and hotkeys keep working. Quit from the tray menu.",
                self._toggle("general", "close_to_tray"),
            )
        )
        alerts = SettingsCard("Notifications", "", "bell")
        alerts.add_row(
            setting_row(
                "Desktop notifications",
                "Show a notification when a clip, screenshot or bookmark is saved.",
                self._toggle("general", "notify"),
            )
        )
        return self._pane(startup, alerts)

    def _build_capture(self) -> QtWidgets.QWidget:
        buffer = SettingsCard("Replay buffer", "How much gameplay Clipz keeps ready to save.", "record")
        buffer.add_row(
            setting_row(
                "Buffer length",
                "Saving a clip keeps this much footage from before you pressed the hotkey.",
                self._spin("recorder", "replay_seconds", 5, 1800, " s"),
                control_width=140,
            )
        )
        if not IS_WINDOWS:
            buffer.add_row(
                setting_row(
                    "Buffer storage",
                    "RAM is fastest and spares your SSD. Disk allows very long buffers.",
                    self._combo("recorder", "replay_storage", ["ram", "disk"]),
                    control_width=140,
                )
            )
        buffer.add_row(
            setting_row(
                "Only record while a game is running",
                "Pauses the buffer on the desktop to save GPU and power. Needs game detection (Steam/Proton or a window match).",
                self._toggle("recorder", "only_record_when_gaming"),
            )
        )

        video = SettingsCard("Video", "Quality and what gets captured.", "video")
        video.add_row(
            setting_row("Frame rate", "", self._spin("recorder", "fps", 15, 240, " fps"), control_width=140)
        )
        if not IS_WINDOWS:
            video.add_row(
                setting_row(
                    "Video codec",
                    "H.264 is the most compatible. HEVC/AV1 give smaller files on supported GPUs.",
                    self._combo("recorder", "codec", ["h264", "hevc", "av1", "auto"]),
                    control_width=140,
                )
            )
            video.add_row(
                setting_row(
                    "Container",
                    "",
                    self._combo("recorder", "container", ["mp4", "mkv"]),
                    control_width=140,
                )
            )
            video.add_row(
                setting_row(
                    "Bitrate mode",
                    "CBR is recommended for replay buffers because it keeps RAM use predictable.",
                    self._combo("recorder", "bitrate_mode", ["cbr", "vbr", "qp"]),
                    control_width=140,
                )
            )
        video.add_row(
            setting_row(
                "Bitrate / quality",
                "kbps for CBR (for example 20000), or medium · high · very_high · ultra for QP/VBR.",
                self._line("recorder", "quality", "20000", "20000"),
                control_width=170,
            )
        )
        video.add_row(
            setting_row(
                "Resolution",
                "0x0 records at the monitor's native size. Use 1920x1080 to downscale.",
                self._line("recorder", "resolution", "0x0", "0x0"),
                control_width=170,
            )
        )
        if not IS_WINDOWS:
            video.add_row(
                setting_row(
                    "Capture target",
                    "screen, focused, portal (Wayland screen-cast picker) or a monitor name such as DP-1.",
                    self._combo("recorder", "capture_target", ["screen", "focused", "portal"], editable=True),
                    control_width=170,
                )
            )
        video.add_row(
            setting_row("Capture mouse cursor", "", self._toggle("recorder", "capture_cursor"))
        )

        audio = SettingsCard("Audio", "Each source is saved as its own track so you can mute or mix it later.", "mic")
        self.s_audio_system = ToggleSwitch()
        self.s_audio_system.toggled.connect(self._on_edited)
        self.s_audio_mic = ToggleSwitch()
        self.s_audio_mic.toggled.connect(self._on_edited)
        audio.add_row(setting_row("Game & system audio", "Everything you hear.", self.s_audio_system))
        audio.add_row(setting_row("Microphone", "Your voice on a separate track.", self.s_audio_mic))
        audio.add_row(
            setting_row(
                "Audio codec",
                "",
                self._combo("recorder", "audio_codec", ["aac", "opus"]),
                control_width=140,
            )
        )
        audio.add_row(
            setting_row(
                "Audio bitrate",
                "",
                self._spin("recorder", "audio_bitrate_kbps", 32, 512, " kbps"),
                control_width=140,
            )
        )
        note = QtWidgets.QLabel("Restart of the replay buffer is automatic when you save capture changes.")
        note.setObjectName("mutedText")
        if IS_WINDOWS:
            return self._pane(buffer, video, self._windows_capture_card(), audio, note)
        return self._pane(buffer, video, audio, note)

    def _windows_capture_card(self) -> SettingsCard:
        card = SettingsCard(
            "Windows capture",
            "How the screen and sound are captured. The defaults work for most PCs.",
            "monitor",
        )
        card.add_row(
            setting_row(
                "Screen capture method",
                "ddagrab is fastest (uses the GPU). gdigrab is the compatible fallback. Auto picks the best that works.",
                self._combo("recorder", "capture_method", ["auto", "ddagrab", "gdigrab"]),
                control_width=160,
            )
        )
        self.s_win_system_audio = self._combo("recorder", "windows_system_audio", ["auto", "none"], editable=True)
        self.s_win_mic = self._combo("recorder", "windows_mic_device", [""], editable=True)
        card.add_row(
            setting_row(
                "Game & system audio device",
                "A loopback device such as Stereo Mix or virtual-audio-capturer. Auto finds one if it exists.",
                self.s_win_system_audio,
                control_width=260,
            )
        )
        card.add_row(
            setting_row(
                "Microphone device",
                "Leave empty to record without a microphone track.",
                self.s_win_mic,
                control_width=260,
            )
        )
        detect = QtWidgets.QPushButton("Detect audio devices")
        detect.clicked.connect(self._detect_audio_devices)
        card.add_row(setting_row("Audio devices", "Fills the two lists above with what Windows reports.", detect))
        return card

    def _detect_audio_devices(self) -> None:
        from ..ffbuffer import list_dshow_audio_devices

        devices = list_dshow_audio_devices()
        if not devices:
            self.notify.emit("No DirectShow audio devices found. Is ffmpeg available?", "error")
            return
        for combo, extras in ((self.s_win_system_audio, ["auto", "none"]), (self.s_win_mic, [""])):
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems([*extras, *devices])
            combo.setCurrentText(current)
            combo.blockSignals(False)
        self.notify.emit(f"Found {len(devices)} audio device{'s' if len(devices) != 1 else ''}.", "success")

    def _build_library(self) -> QtWidgets.QWidget:
        files = SettingsCard("Clip library", "Where clips live and how they are organized.", "folder")
        self.s_clips_dir = self._line("general", "clips_dir", "~/Videos/Clipz", "~/Videos/Clipz")
        browse = QtWidgets.QPushButton("Browse…")
        browse.clicked.connect(lambda: self._browse_dir(self.s_clips_dir, "Choose your clips folder"))
        row = setting_row("Clips folder", "Saved clips are moved here and indexed in the library.")
        row.layout().addWidget(self._path_row(self.s_clips_dir, browse))
        row.layout().itemAt(1).widget().setFixedWidth(380)
        files.add_row(row)
        files.add_row(
            setting_row(
                "Sort clips into game folders",
                "For example Videos/Clipz/Counter-Strike_2/…",
                self._toggle("general", "organize_by_game"),
            )
        )
        storage = SettingsCard("Storage", "Keep the library from filling your disk.", "drive")
        storage.add_row(
            setting_row(
                "Storage limit",
                "Clipz can remove your oldest clips once the library passes this size.",
                self._dspin("general", "max_storage_gb", 1.0, 2000.0, 1, " GB"),
                control_width=140,
            )
        )
        storage.add_row(
            setting_row(
                "Delete oldest clips automatically",
                "Favorites are never removed.",
                self._toggle("general", "auto_cleanup"),
            )
        )
        cleanup = QtWidgets.QPushButton("Run cleanup now")
        cleanup.clicked.connect(self.cleanup_requested)
        storage.add_row(
            setting_row(
                "Clean up now",
                "Removes the oldest non-favorite clips until the library fits under the limit (uses the saved limit).",
                cleanup,
            )
        )
        return self._pane(files, storage)

    def _build_autoclip(self) -> QtWidgets.QWidget:
        engine = SettingsCard(
            "Auto-clip engine",
            "Saves a clip by itself when a supported game reports a highlight. The replay buffer must be running.",
            "bolt",
        )
        engine.add_row(
            setting_row(
                "Enable auto-clipping",
                "Master switch for every source below.",
                self._toggle("autoclip", "enabled"),
            )
        )
        engine.add_row(
            setting_row(
                "Cooldown between clips",
                "Ignore new highlights for this long after one is saved.",
                self._spin("autoclip", "cooldown_seconds", 0, 3600, " s"),
                control_width=140,
            )
        )
        engine.add_row(
            setting_row(
                "Wait after the highlight",
                "Lets the reaction and aftermath finish before the clip is saved.",
                self._spin("autoclip", "post_event_delay_seconds", 0, 300, " s"),
                control_width=140,
            )
        )

        games = SettingsCard(
            "Supported games",
            "Clipz finds your games (on any drive) and sets up the config file each one needs, so you don't have to.",
            "gamepad",
        )
        games.add_row(
            setting_row(
                "Set up supported games automatically",
                "Creates or repairs each game's config whenever Clipz runs, including after you install a new game.",
                self._toggle("autoclip", "auto_install_game_configs"),
            )
        )
        self.games_host = QtWidgets.QWidget()
        self.games_layout = QtWidgets.QVBoxLayout(self.games_host)
        self.games_layout.setContentsMargins(0, 4, 0, 4)
        self.games_layout.setSpacing(0)
        self.games_layout.addWidget(self._games_placeholder("Looking for games…"))
        games.add_row(self.games_host)
        self.s_extra_libraries = QtWidgets.QLineEdit()
        self.s_extra_libraries.setPlaceholderText("D:\\SteamLibrary, /mnt/games/SteamLibrary")
        self.s_extra_libraries.textChanged.connect(self._on_edited)
        games.add_row(
            setting_row(
                "Extra Steam library folders",
                "Only needed if a game isn't found. Separate several folders with commas.",
                self.s_extra_libraries,
                control_width=300,
            )
        )
        rescan = QtWidgets.QPushButton("Rescan games")
        rescan.clicked.connect(self.refresh_games)
        games.add_row(setting_row("Rescan", "Look again after installing a game or changing folders.", rescan))

        gsi = SettingsCard(
            "Game-state integration",
            "Counter-Strike 2 and Dota 2 report kills straight to Clipz on this computer.",
            "gamepad",
        )
        gsi.add_row(
            setting_row(
                "Listen for game events",
                "A tiny local listener (never leaves your machine).",
                self._toggle("autoclip", "gsi_enabled"),
            )
        )
        gsi.add_row(
            setting_row(
                "Listener address",
                "",
                self._line("autoclip", "gsi_host", "127.0.0.1", "127.0.0.1"),
                control_width=170,
            )
        )
        gsi.add_row(
            setting_row("Listener port", "", self._spin("autoclip", "gsi_port", 1, 65535), control_width=140)
        )
        gsi.add_row(
            setting_row(
                "CS2: clip a multi-kill from",
                "One clip per round, from 5 s before your first kill to 5 s after your last. 3 = triple kill or better.",
                self._spin("autoclip", "gsi_min_multikill", 2, 20, " kills"),
                control_width=140,
            )
        )
        gsi.add_row(
            setting_row(
                "CS2: clip bomb defuses",
                "Only when CS2 confirms you made the defuse, never a teammate's or an enemy's. Spectated players are never clipped.",
                self._toggle("autoclip", "gsi_clip_bomb_defuse"),
            )
        )
        gsi.add_row(
            setting_row(
                "Dota 2: clip kill streaks from",
                "",
                self._spin("autoclip", "gsi_dota_min_kill_streak", 1, 30, " kills"),
                control_width=140,
            )
        )

        logs = SettingsCard(
            "Game log watchers",
            "Clip when a line matching your rule is written to a game's log file.",
            "film",
        )
        self.watchers_list = QtWidgets.QListWidget()
        self.watchers_list.setMinimumHeight(130)
        self.watchers_list.itemDoubleClicked.connect(lambda _item: self._edit_watcher())
        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(8)
        add = QtWidgets.QPushButton("Add watcher")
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

        audio = SettingsCard(
            "Audio spike trigger",
            "Works in any game: clips when the chosen audio source gets suddenly loud (hype reactions, big moments).",
            "wave",
        )
        audio.add_row(
            setting_row(
                "Enable audio spike clipping",
                "Listens to the source below through PipeWire. Nothing is recorded or stored.",
                self._toggle("autoclip", "audio_spike_enabled"),
            )
        )
        audio.add_row(
            setting_row(
                "Loudness threshold",
                "Closer to 0 dBFS needs a louder spike.",
                self._dspin("autoclip", "audio_spike_threshold_db", -120.0, 0.0, 1, " dBFS"),
                control_width=150,
            )
        )
        audio.add_row(
            setting_row(
                "Spike must last",
                "",
                self._spin("autoclip", "audio_spike_duration_ms", 50, 30000, " ms"),
                control_width=150,
            )
        )
        audio.add_row(
            setting_row(
                "Audio source",
                "@DEFAULT_AUDIO_SOURCE@ is your default microphone.",
                self._line("autoclip", "audio_spike_source", "@DEFAULT_AUDIO_SOURCE@", "@DEFAULT_AUDIO_SOURCE@"),
                control_width=240,
            )
        )
        audio.add_row(
            setting_row(
                "Clip label",
                "Used in the file name.",
                self._line("autoclip", "audio_spike_label", "AudioSpike", "AudioSpike"),
                control_width=170,
            )
        )
        note = QtWidgets.QLabel(
            "Clipz never guesses highlights from your gameplay. It needs one of these sources. "
            "Restart of the replay buffer is automatic when you save auto-clip changes."
        )
        note.setObjectName("mutedText")
        note.setWordWrap(True)
        return self._pane(engine, games, gsi, logs, audio, note)

    def _build_overlay(self) -> QtWidgets.QWidget:
        card = SettingsCard(
            "Game bar",
            "A small floating panel with replay status and quick buttons. It is a normal always-on-top window, "
            "so it may not appear over exclusive-fullscreen games.",
            "gamepad",
        )
        card.add_row(
            setting_row("Show the game bar when Clipz starts", "", self._toggle("overlay", "show_on_start"))
        )
        card.add_row(
            setting_row(
                "Show auto-clip detections",
                "Pops up for a few seconds whenever a highlight is detected.",
                self._toggle("overlay", "show_auto_clip_events"),
            )
        )
        card.add_row(
            setting_row(
                "Position",
                "Some Wayland compositors choose the position themselves.",
                self._combo("overlay", "corner", ["top-left", "top-right", "bottom-left", "bottom-right"]),
                control_width=160,
            )
        )
        return self._pane(card)

    def _build_shortcuts(self) -> QtWidgets.QWidget:
        system = SettingsCard(
            "System-wide hotkeys",
            "Register the keys below with your desktop so they work while a game has focus.",
            "keyboard",
        )
        self.s_global = ToggleSwitch()
        self.s_global.toggled.connect(self._on_edited)
        self.s_global.toggled.connect(lambda _on: self._refresh_shortcut_rows())
        row = setting_row("Enable system-wide hotkeys", "", self.s_global)
        self.hotkey_summary = row.hint_label  # type: ignore[attr-defined]
        system.add_row(row)

        keys = SettingsCard(
            "Key bindings",
            "Click a field and press the combination you want. Use Alt, Ctrl or Meta (or an F-key) so it can be "
            "system-wide. Bare keys only work while Clipz is focused.",
            "keyboard",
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
        reset_layout.setContentsMargins(0, 12, 0, 12)
        reset = QtWidgets.QPushButton("Reset to defaults")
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
        self.dirty_label.setText("You have unsaved changes" if dirty else "All changes saved")
        self.dirty_label.setObjectName("warnText" if dirty else "mutedText")
        repolish(self.dirty_label)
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
            return widget.isChecked()  # type: ignore[attr-defined]
        if binding.kind in {"spin", "dspin"}:
            return widget.value()  # type: ignore[attr-defined]
        if binding.kind == "combo":
            return widget.currentText().strip()  # type: ignore[attr-defined]
        return widget.text().strip() or binding.fallback  # type: ignore[attr-defined]

    @staticmethod
    def _write(binding: _Binding, value: Any) -> None:
        widget = binding.widget
        if binding.kind == "toggle":
            widget.setChecked(bool(value))  # type: ignore[attr-defined]
        elif binding.kind == "spin":
            widget.setValue(int(value))  # type: ignore[attr-defined]
        elif binding.kind == "dspin":
            widget.setValue(float(value))  # type: ignore[attr-defined]
        elif binding.kind == "combo":
            text = str(value)
            if widget.findText(text) < 0:  # type: ignore[attr-defined]
                widget.addItem(text)  # type: ignore[attr-defined]
            widget.setCurrentText(text)  # type: ignore[attr-defined]
        else:
            widget.setText(str(value))  # type: ignore[attr-defined]

    def load(self, cfg: dict[str, Any]) -> None:
        """Populate every control from `cfg`."""
        self._loading = True
        try:
            self._cfg = copy.deepcopy(cfg)
            for binding in self._bindings:
                value = cfg.get(binding.section, {}).get(binding.key)
                if value is None:
                    value = DEFAULT_CONFIG.get(binding.section, {}).get(binding.key, "")
                self._write(binding, value)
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
            self.s_extra_libraries.setText(", ".join(str(p) for p in cfg.get("autoclip", {}).get("extra_steam_libraries", [])))
            self._refresh_shortcut_rows()
        finally:
            self._loading = False
        self._set_dirty(False)

    def collect(self) -> dict[str, Any]:
        """The loaded config with every edited control written back."""
        cfg = copy.deepcopy(self._cfg)
        for binding in self._bindings:
            cfg.setdefault(binding.section, {})[binding.key] = self._read(binding)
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
                    "Duplicate shortcut",
                    f"{sequence} is assigned to both “{SHORTCUT_LABELS[used[sequence]]}” and "
                    f"“{SHORTCUT_LABELS[action]}”. Choose a unique shortcut or clear one.",
                )
            used[sequence] = action
        return None

    # ------------------------------------------------------------------ shortcuts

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
            if not sequence:
                row.set_status("off", "Not set", "")
                continue
            if action == "open_settings":
                row.set_status("inapp", "In-app", "Works while Clipz is focused.")
                continue
            problem = global_shortcut_problem(sequence)
            if problem:
                row.set_status("inapp", "In-app only", problem, warn=True)
                continue
            if not enabled:
                row.set_status("inapp", "In-app", "Works while Clipz is focused. Turn on system-wide hotkeys for in-game use.")
                continue
            state = self._hotkey_states.get(action)
            applied = self._hotkey_applied.get(action, "")
            if state is None or not self._hotkey_global or applied != sequence:
                row.set_status("pending", "On save", "Becomes system-wide when you save.")
                continue
            warning = global_shortcut_warning(sequence)
            if state.status == "active":
                row.set_status("active", "System-wide", warning or "", warn=bool(warning))
            elif state.status == "pending":
                row.set_status("pending", "Pending", state.detail)
            elif state.status == "conflict":
                row.set_status("conflict", "Conflict", state.detail, warn=True)
            elif state.status == "error":
                row.set_status("error", "Unavailable", state.detail, warn=True)
            else:
                row.set_status("inapp", "In-app", state.detail)

    # ------------------------------------------------------------------ games / watchers

    _STATE_CHIPS = {
        "installed": ("active", "Set up"),
        "outdated": ("pending", "Needs update"),
        "missing": ("conflict", "Not set up"),
        "not_installed": ("inapp", "Not installed"),
    }

    @staticmethod
    def _games_placeholder(text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        label.setObjectName("settingHint")
        label.setContentsMargins(0, 10, 0, 10)
        return label

    def refresh_games(self) -> None:
        """Rescan for supported games in the background."""
        if getattr(self, "_games_worker", None) is not None and self._games_worker.isRunning():
            return
        self._games_worker = _GamesWorker(self.collect(), self)
        self._games_worker.done.connect(self._show_games)
        self._games_worker.start()

    def shutdown(self) -> None:
        worker = getattr(self, "_games_worker", None)
        if worker is not None:
            worker.wait(15000)

    def _show_games(self, results: list[Any]) -> None:
        while self.games_layout.count():
            item = self.games_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not results:
            self.games_layout.addWidget(self._games_placeholder("No supported games were found."))
            return
        for status in results:
            self.games_layout.addWidget(self._game_row(status))

    def _game_row(self, status: Any) -> QtWidgets.QWidget:
        row = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(row)
        layout.setContentsMargins(0, 10, 0, 10)
        layout.setSpacing(16)
        text = QtWidgets.QVBoxLayout()
        text.setSpacing(3)
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(10)
        title = QtWidgets.QLabel(status.name)
        title.setObjectName("settingTitle")
        state, label = self._STATE_CHIPS[status.state]
        chip = QtWidgets.QLabel(label)
        chip.setObjectName("statusChip")
        chip.setProperty("state", state)
        head.addWidget(title)
        head.addWidget(chip)
        head.addStretch()
        text.addLayout(head)
        hint_text = integrations.describe_path(status.install_path) or "Install the game through Steam and Clipz will find it."
        if status.found and status.integration.note:
            hint_text += "\n" + status.integration.note
        hint = QtWidgets.QLabel(hint_text)
        hint.setObjectName("settingHint")
        hint.setWordWrap(True)
        hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        text.addWidget(hint)
        layout.addLayout(text, 1)
        if status.found and status.state != "installed":
            button = QtWidgets.QPushButton("Update" if status.state == "outdated" else "Set up")
            button.setProperty("primary", "true")
            button.clicked.connect(lambda _c=False, st=status: self._install_game(st))
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _install_game(self, status: Any) -> None:
        cfg = self.collect()
        try:
            written = integrations.install(
                status, str(cfg["autoclip"]["gsi_host"]), int(cfg["autoclip"]["gsi_port"])
            )
        except OSError as exc:
            QtWidgets.QMessageBox.warning(self, f"{status.name} setup failed", str(exc))
            return
        self.notify.emit(f"{status.name} is set up ({written.name}). {status.integration.note}", "success")
        self.refresh_games()

    def _refresh_watchers(self) -> None:
        self.watchers_list.clear()
        for watcher in self._watchers:
            state = "●" if watcher.get("enabled", False) else "○"
            name = str(watcher.get("name") or "Unnamed watcher")
            game = str(watcher.get("game") or "Game")
            rules = len(watcher.get("rules", []))
            item = QtWidgets.QListWidgetItem(f"{state}   {name}   ·   {game}   ·   {rules} rule{'s' if rules != 1 else ''}")
            item.setToolTip(str(watcher.get("path") or "No log path configured"))
            self.watchers_list.addItem(item)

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
            self.notify.emit("Select a log watcher to edit first.", "info")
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
            self.notify.emit("Select a log watcher to remove first.", "info")
            return
        self._watchers.pop(index)
        self._refresh_watchers()
        self._on_edited()
