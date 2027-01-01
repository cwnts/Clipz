"""Main application window: brings together the library, the player, settings, the overlay and the tray."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import autostart, catalog, daemon, integrations
from ..config import expand_path, load_config, runtime_dir, save_config
from ..db import ClipDatabase
from ..edit import Edit, Output
from ..detector import detect_active_context
from ..doctor import run_doctor
from ..games import canonical_game
from ..games_live.screen import forget_unused
from ..global_shortcuts import HOTKEY_LABELS, GlobalHotkeys
from ..namer import sanitize_segment
from ..overlay import read_auto_clip_event, save_from_overlay
from ..recorder import (
    read_recorder_log_tail,
    recorder_unavailable_reason,
    take_screenshot,
    toggle_regular_recording,
    trigger_save_clip,
)
from ..sysinfo import IS_MACOS
from ..tools import enforce_storage_quota, extract_frame, generate_thumbnail, probe_media, remove_file
from . import motion
from .art import ArtStore
from .diagnostics_page import DiagnosticsPage
from .editor_page import EditorPage
from .exporting import ExportJob, reel_of
from .gameart import GameArt
from .library_page import LibraryPage, Readiness, search
from .marks import key_text
from .overlay_session import recording_since
from .overlay_window import GameOverlay
from .palette import Command, CommandPalette
from .settings_page import SECTIONS, SHORTCUT_LABELS, SettingsPage
from .shell import Shell, fade_in
from .status import (
    describe_autoclip,
    describe_engine,
    describe_hotkeys,
    describe_recorder,
    describe_sound,
    format_span,
    live_report,
    playing,
)
from .widgets import Toast, quiet_focus

Qt = QtCore.Qt

_PAGE_LIBRARY, _PAGE_EDITOR, _PAGE_SETTINGS, _PAGE_DIAGNOSTICS = 0, 1, 2, 3
_TICK_SHOWN, _TICK_HIDDEN = 2000, 6000  # how often to look at the recorder and the library, in milliseconds


class TaskWorker(QtCore.QThread):
    """Runs a blocking callable off the UI thread."""

    succeeded = QtCore.pyqtSignal(object)
    failed = QtCore.pyqtSignal(str)

    def __init__(self, fn: Callable[[], Any], parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001 (surface every failure to the user)
            self.failed.emit(str(exc) or exc.__class__.__name__)
        else:
            self.succeeded.emit(result)


class ClipzWindow(QtWidgets.QMainWindow):
    def __init__(self, app_icon: QtGui.QIcon) -> None:
        super().__init__()
        self.app_icon = app_icon
        self.setWindowTitle("Clipz")
        self.setWindowIcon(app_icon)
        self.resize(1360, 860)
        self.setMinimumSize(980, 640)
        self._ui_settings = QtCore.QSettings("Clipz", "Clipz")
        geometry = self._ui_settings.value("geometry")
        if isinstance(geometry, QtCore.QByteArray):
            self.restoreGeometry(geometry)

        self.cfg = load_config()
        self.db = ClipDatabase()
        self.art = ArtStore(self)
        self.games = GameArt(self)
        self.selected_id: int | None = None
        self._workers: list[TaskWorker] = []
        self._export_job: ExportJob | None = None
        self._daemon_proc: subprocess.Popen[bytes] | None = None
        self._spawn_time = 0.0
        self._daemon_busy = False
        self._status: dict[str, Any] | None = None
        self._starting = False
        self._fingerprint: tuple[int, int, int] | None = None
        self._doctor_text = "Running checks"
        self._engine = ("Checking", "", "off")
        self._clip_due = 0.0  # until when a clip that was asked for should appear
        self._force_quit = False
        self._quitting = False
        self._tray_hint_shown = False
        self._was_maximized = False
        self._overlay_last_timestamp = time.time()
        self.shortcuts: list[QtGui.QShortcut] = []
        self.tray: QtWidgets.QSystemTrayIcon | None = None
        self._tick_timer = QtCore.QTimer(self)
        self._tick_timer.setInterval(_TICK_SHOWN)
        self._tick_timer.timeout.connect(self._tick)

        self._build_ui()
        self.toast = Toast(self.centralWidget())
        self.overlay = GameOverlay(self.art, self.games, self)
        self.overlay.action_requested.connect(self._on_overlay_action)
        self.overlay.clip_requested.connect(self._on_overlay_clip)
        self.overlay.clip_watched.connect(self._mark_seen)
        self.overlay.list_toggled.connect(self._toggle_favorite)
        self.overlay.opened.connect(self._sync_live)
        self.overlay.opened.connect(self._tick)  # it shows the library, which may be a few seconds old
        self.overlay.closed.connect(self._sync_live)
        self._apply_options()

        self.hotkeys = GlobalHotkeys(self)
        self.hotkeys.activated.connect(self._run_action)
        self.hotkeys.changed.connect(self._on_hotkeys_changed)

        self._build_tray()
        self.settings_page.load(self.cfg)
        self.settings_page.refresh_games()
        self._build_shortcuts()
        self._apply_hotkeys()
        self.games.look_up(self.cfg.get("autoclip", {}).get("extra_steam_libraries", []))
        self._reload_library()
        self._tick()
        self._refresh_diagnostics(rerun=True)
        quiet_focus(self.centralWidget())
        self.stack.setFocus()

        self._tick_timer.start()
        self._watch_runtime_dir()
        QtCore.QTimer.singleShot(800, self._autostart_daemon)
        QtCore.QTimer.singleShot(1500, self._auto_setup_games)

    def _watch_runtime_dir(self) -> None:
        """The recorder leaves its news in this folder, so nothing has to ask for it all the time."""
        self._overlay_timer = QtCore.QTimer(self)  # only for a folder that can't be watched
        self._overlay_timer.setInterval(4000)
        self._overlay_timer.timeout.connect(self._poll_overlay_event)
        self._news = QtCore.QTimer(self)  # a file that is replaced changes the folder more than once
        self._news.setSingleShot(True)
        self._news.setInterval(120)
        self._news.timeout.connect(self._on_runtime_news)
        self._watcher = QtCore.QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _path: self._news.start())
        folder = runtime_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if not self._watcher.addPath(str(folder)):
            self._overlay_timer.start()

    def _on_runtime_news(self) -> None:
        if self._quitting:
            return
        if not self._watcher.directories():  # the folder itself was removed, and Qt forgets it then
            self._overlay_timer.start()
        self._poll_overlay_event()
        if daemon.status_path().exists() != (self._status is not None):  # the recorder came or went
            self._tick()

    # ------------------------------------------------------------------ UI construction

    def _build_ui(self) -> None:
        self.shell = Shell(self.app_icon, self.games)
        self.setCentralWidget(self.shell)
        self.stack = self.shell.stack
        self.commands = CommandPalette(self.shell)
        self.shell.resized.connect(self.commands.dismiss)
        self.library_page = LibraryPage(self.art, self.games)
        self.editor_page = EditorPage(self.art, self.games)
        self.settings_page = SettingsPage(self.games)
        self.settings_page.clips_of = lambda game: self.library_page.library.of_game(game)
        self.diagnostics_page = DiagnosticsPage()
        for page in (self.library_page, self.editor_page, self.settings_page, self.diagnostics_page):
            self.stack.addWidget(page)

        rail = self.shell.rail
        rail.place_requested.connect(self._go)
        rail.settings_requested.connect(lambda: self._show_page(_PAGE_SETTINGS))

        strip = self.shell.strip
        strip.action_requested.connect(self._run_action)
        strip.start_requested.connect(self._start_daemon)
        strip.quality_requested.connect(lambda: self._open_settings_section("capture"))
        strip.search_changed.connect(self._on_search)
        strip.state.clicked.connect(self._toggle_status_panel)

        panel = self.shell.status_panel
        panel.replay_toggled.connect(self._toggle_daemon)
        panel.eco_toggled.connect(self._set_eco)
        panel.hotkeys_requested.connect(self._on_panel_hotkeys)
        panel.settings_requested.connect(self._open_settings_section)
        panel.screenshot_requested.connect(self._take_screenshot)
        panel.folder_requested.connect(self._open_clips_folder)
        panel.diagnostics_requested.connect(lambda: self._show_page(_PAGE_DIAGNOSTICS))

        page = self.library_page
        page.play_requested.connect(self._play)
        page.trim_requested.connect(self._edit)
        page.favorite_toggled.connect(self._toggle_favorite)
        page.delete_requested.connect(self._delete_selected)
        page.clip_context.connect(self._clip_context_menu)
        page.save_requested.connect(lambda: self._save_clip(None))
        page.start_requested.connect(self._start_daemon)
        page.hotkeys_requested.connect(self._turn_on_hotkeys)
        page.rules_requested.connect(lambda game: self._open_settings_section(f"game:{game}"))
        page.hotkeys_declined.connect(self._decline_hotkeys)
        page.search_cleared.connect(strip.close_search)
        page.search_requested.connect(strip.search_for)
        page.reel_requested.connect(self._make_reel)
        page.place_changed.connect(lambda _place: self._sync_rail())

        editor = self.editor_page
        self.commands.closed.connect(lambda: editor.set_covered(False))
        editor.back_requested.connect(lambda: self._show_page(_PAGE_LIBRARY))
        editor.neighbour_requested.connect(self._open_neighbour)
        editor.fullscreen_requested.connect(self._set_fullscreen)
        editor.external_play_requested.connect(self._play_external)
        editor.favorite_requested.connect(self._toggle_favorite)
        editor.folder_requested.connect(self._show_in_folder)
        editor.delete_requested.connect(self._delete_selected)
        editor.clip_chosen.connect(self._play)
        editor.edit_changed.connect(lambda clip_id, edit: self.db.update_clip(clip_id, edit=edit))
        editor.export_requested.connect(self._export)
        editor.export_stop_requested.connect(self._stop_export)
        editor.frame_requested.connect(self._save_frame)
        editor.picture_requested.connect(self._save_picture)
        editor.tags_requested.connect(self._save_tags)
        editor.rename_requested.connect(self._rename_clip)
        editor.open_export_requested.connect(self._open_export)
        editor.export_folder_requested.connect(self._show_export_in_folder)
        editor.copy_export_requested.connect(self._copy_export)

        self.settings_page.save_requested.connect(self._save_settings)
        self.settings_page.cleanup_requested.connect(self._run_cleanup)
        self.settings_page.notify.connect(self._notify)
        self.settings_page.diagnostics_requested.connect(lambda: self._show_page(_PAGE_DIAGNOSTICS))
        self.diagnostics_page.rerun_requested.connect(lambda: self._refresh_diagnostics(rerun=True))

    def _build_tray(self) -> None:
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QtWidgets.QSystemTrayIcon(self.app_icon, self)
        self.tray.setToolTip("Clipz")
        menu = QtWidgets.QMenu()
        menu.addAction("Open Clipz", self.show_window)
        menu.addSeparator()
        self.tray_status = menu.addAction("Replay buffer: off")
        self.tray_status.setEnabled(False)
        self.tray_toggle = menu.addAction("Turn on the replay buffer", self._toggle_daemon)
        menu.addSeparator()
        menu.addAction("Save clip", lambda: self._save_clip(None))
        menu.addAction("Save the last 30 seconds", lambda: self._save_clip(30))
        menu.addAction("Take a screenshot", self._take_screenshot)
        menu.addAction("Start or stop recording", self._toggle_recording_shortcut)
        menu.addAction("Add a bookmark", self._drop_bookmark)
        menu.addAction("Open the overlay", self._toggle_overlay)
        menu.addSeparator()
        menu.addAction("Quit Clipz", self._quit_app)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    # ------------------------------------------------------------------ small helpers

    def _notify(self, message: str, kind: str = "info", duration_ms: int = 3800, action: str = "") -> None:
        """Say what happened: in the window, and over the game when that is what the player is looking at.

        `action` is the hotkey action this answers, so that the message over the game can show its key.
        """
        self.toast.show_message(message, kind, duration_ms)
        if not self.isActiveWindow():
            self.overlay.notify(message, kind, action=action)

    def _warn(self, title: str, message: str) -> None:
        QtWidgets.QMessageBox.warning(self, title, message)

    def _run_task(
        self,
        fn: Callable[[], Any],
        on_done: Callable[[Any], None],
        *,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        worker = TaskWorker(fn, self)
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            worker.deleteLater()

        def _err(message: str) -> None:
            if on_error is not None:
                on_error(message)
            else:
                self._warn("Clipz", message)

        worker.succeeded.connect(on_done)
        worker.failed.connect(_err)
        # Only now has the thread ended. The two signals above are sent from inside it, and Qt aborts the whole
        # program when a thread is deleted that still runs.
        worker.finished.connect(_cleanup)
        worker.start()

    def _show_page(self, index: int) -> None:
        if index != _PAGE_EDITOR and self.isFullScreen():
            self._set_fullscreen(False)
        self.shell.status_panel.dismiss()
        self.commands.dismiss()
        moved = index != self.stack.currentIndex()
        self.stack.setCurrentIndex(index)
        self._sync_rail()
        self._sync_live()
        if moved and index != _PAGE_EDITOR and self.isVisible():
            fade_in(self.stack.currentWidget())
        if index == _PAGE_DIAGNOSTICS:
            self._refresh_diagnostics(rerun=True)
        elif index == _PAGE_EDITOR:
            self.editor_page.setFocus()

    def _sync_rail(self) -> None:
        """Mark where we are. The player belongs to the place it was opened from."""
        index = self.stack.currentIndex()
        in_library = index in (_PAGE_LIBRARY, _PAGE_EDITOR)
        self.shell.rail.set_place(self.library_page.place if in_library else "settings")

    def _go(self, place: str) -> None:
        """Home, Clips, Favorites or one game."""
        here = self.stack.currentIndex() == _PAGE_LIBRARY and self.library_page.place == place
        self.shell.strip.close_search()
        if here:
            self.library_page.scroll_to_top()
            return
        self.library_page.show_place(place)
        self._show_page(_PAGE_LIBRARY)

    def _toggle_status_panel(self) -> None:
        panel = self.shell.status_panel
        if panel.isVisible():
            panel.dismiss()
        else:
            panel.open_under(self.shell.strip.state)

    def _open_settings_section(self, section: str) -> None:
        """`section` is one of the settings' topics, or "game:<name>" for the auto-clipping rules of one game."""
        self._show_page(_PAGE_SETTINGS)
        if section == "autoclip" and playing(self._status):
            section = f"game:{playing(self._status)}"
        if section.startswith("game:"):
            self.settings_page.show_game(section[5:])
        else:
            self.settings_page.show_section(section)

    def _sync_live(self) -> None:
        """Moving previews and new artwork only while somebody is looking, and nothing at all next to a running game."""
        shown = self.isVisible() and not self.isMinimized()
        live = shown and self.isActiveWindow()
        resting = not shown or (not live and bool(playing(self._status)))
        self.art.set_active(not resting or self.overlay.is_open())
        if resting:
            self.library_page.rest()
        else:
            self.library_page.set_live(live and self.stack.currentIndex() == _PAGE_LIBRARY)
        self._pace()

    def _pace(self) -> None:
        """Look less often while the window can't be seen, unless a clip is about to arrive."""
        shown = self.isVisible() and not self.isMinimized()
        wanted = _TICK_SHOWN if shown or time.monotonic() < self._clip_due else _TICK_HIDDEN
        if wanted == self._tick_timer.interval():
            return
        self._tick_timer.setInterval(wanted)
        if shown and self._tick_timer.isActive():  # what the window shows may be a few seconds old
            QtCore.QTimer.singleShot(0, self._tick)

    def _expect_clip(self) -> None:
        self._clip_due = time.monotonic() + 20.0
        self._pace()

    def changeEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.Type.ActivationChange, QtCore.QEvent.Type.WindowStateChange):
            if hasattr(self, "overlay"):
                self._sync_live()

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_live()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # noqa: N802
        super().hideEvent(event)
        self._sync_live()

    def _set_fullscreen(self, on: bool) -> None:
        if on == self.isFullScreen():
            return
        if on:
            self._was_maximized = self.isMaximized()
            self.showFullScreen()
        elif self._was_maximized:
            self.showMaximized()
        else:
            self.showNormal()
        self.shell.set_bare(on)
        self.editor_page.set_fullscreen(on)

    def _apply_options(self) -> None:
        """Everything in the settings that only concerns this window and the overlay."""
        options = self.cfg.get("ui", {})
        motion.set_enabled(bool(options.get("animations", True)) and not motion.system_prefers_less())
        self.library_page.set_previews(bool(options.get("previews", True)))
        self.editor_page.autoplay_next = bool(options.get("autoplay_next", True))
        self.overlay.set_config(self.cfg)
        strip = self.shell.strip
        self.shell.rail.set_settings_key(str(self.cfg.get("shortcuts", {}).get("open_settings", "")))
        strip.set_keys(self.cfg.get("shortcuts", {}))
        strip.set_quality(self._quality_text())

    def _quality_text(self) -> str:
        """What a new clip will look like, such as "1080p, 60 fps"."""
        recorder = self.cfg["recorder"]
        height = str(recorder.get("resolution", "0x0")).lower().partition("x")[2]
        lines = int(height) if height.isdigit() else 0
        if not lines:  # as large as the screen
            screen = QtGui.QGuiApplication.primaryScreen()
            size = screen.size() * screen.devicePixelRatio() if screen else QtCore.QSize(0, 0)
            lines = min(size.width(), size.height())
        return f"{lines}p, {recorder.get('fps', 60)} fps" if lines else f"{recorder.get('fps', 60)} fps"

    def show_window(self) -> None:
        if self.isMinimized() or not self.isVisible():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------ shortcuts and actions

    def _action_map(self) -> dict[str, Callable[[], None]]:
        return {
            "save_clip": lambda: self._save_clip(None),
            "save_30s": lambda: self._save_clip(30),
            "screenshot": self._take_screenshot,
            "toggle_recording": self._toggle_recording_shortcut,
            "bookmark": self._drop_bookmark,
            "toggle_overlay": self._toggle_overlay,
            "open_settings": lambda: (self.show_window(), self._show_page(_PAGE_SETTINGS)),
        }

    def _run_action(self, action: str) -> None:
        callback = self._action_map().get(action)
        if callback is not None:
            callback()

    def _build_shortcuts(self) -> None:
        for shortcut in self.shortcuts:
            shortcut.setParent(None)
            shortcut.deleteLater()
        self.shortcuts = []
        used: set[str] = set()

        def _register(sequence: str, callback: Callable[[], None]) -> None:
            if not sequence or sequence in used:
                return
            used.add(sequence)
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
            shortcut.activated.connect(callback)
            self.shortcuts.append(shortcut)

        configured = self.cfg.get("shortcuts", {})
        for action, callback in self._action_map().items():
            _register(str(configured.get(action, "")).strip(), callback)
        _register("Ctrl+F", self._start_search)
        _register("Ctrl+K", self._toggle_palette)
        _register("F5", self._manual_refresh)
        _register("Esc", self._escape)

    def _toggle_palette(self) -> None:
        if self.commands.isVisible():
            self.commands.dismiss()
        elif not self.overlay.is_open():  # the overlay is a window of its own, on top of a game
            self.shell.status_panel.dismiss()
            self.editor_page.set_covered(True)
            self.commands.open(self._all_commands(), self._clip_commands)

    def _all_commands(self) -> list[Command]:
        """What the command palette offers besides clips."""
        keys = self.cfg.get("shortcuts", {})
        running = self._status is not None or self._starting
        recording = recording_since(self._status) is not None
        eco = bool(self.cfg["recorder"].get("only_record_when_gaming"))

        def do(title: str, glyph: str, run: Callable[[], Any], action: str = "", words: str = "") -> Command:
            return Command("Actions", title, glyph, run, key=str(keys.get(action, "")), words=words)

        def go(title: str, glyph: str, run: Callable[[], Any], key: str = "", words: str = "") -> Command:
            return Command("Go to", title, glyph, run, key=key, words=words)

        def highlights() -> None:
            self.shell.strip.close_search()
            self.library_page.show_place("clips", kind="auto")
            self._show_page(_PAGE_LIBRARY)

        return [
            do("Save clip", "save", lambda: self._save_clip(None), "save_clip"),
            do("Save last 30 seconds", "clock30", lambda: self._save_clip(30), "save_30s", "clip"),
            do("Take screenshot", "camera", self._take_screenshot, "screenshot", "picture"),
            do(
                "Stop recording" if recording else "Start recording", "record", self._toggle_recording_shortcut,
                "toggle_recording", "start stop continuous record",
            ),
            do("Add bookmark", "bookmark", self._drop_bookmark, "bookmark"),
            do(
                "Turn off the replay buffer" if running else "Turn on the replay buffer", "power", self._toggle_daemon,
                words="toggle start stop recorder",
            ),
            do(
                "Turn off Game-only Eco" if eco else "Turn on Game-only Eco", "gamepad", lambda: self._set_eco(not eco),
                words="toggle mode gpu only record while a game is running",
            ),
            do("Open clips folder", "folder", self._open_clips_folder, words="files"),
            do("Run diagnostics", "pulse", lambda: self._show_page(_PAGE_DIAGNOSTICS), words="check report problem"),
            go("Home", "home", lambda: self._go("home")),
            go("All clips", "clips", lambda: self._go("clips"), words="library"),
            go("Favorites", "star", lambda: self._go("favorites")),
            go("Highlights", "bolt", highlights, words="auto plays best"),
            go("Unwatched clips", "play", lambda: self.shell.strip.search_for("unwatched"), words="new"),
            go("Settings", "gear", lambda: self._show_page(_PAGE_SETTINGS), str(keys.get("open_settings", "")), "options"),
            *(
                go(f"{label} settings", "settings", lambda key=key: self._open_settings_section(key), words="options")
                for key, label in SECTIONS
            ),
            go("Diagnostics", "pulse", lambda: self._show_page(_PAGE_DIAGNOSTICS)),
            *(
                Command(
                    "Games", name, "gamepad", lambda name=name: self._go(f"game:{name}"),
                    note=f"{count} clip{'' if count == 1 else 's'}", words="game",
                )
                for name, count in self.library_page.library.games()
            ),
        ]  # fmt: skip

    def _clip_commands(self, query: str) -> list[Command]:
        """The newest clips that answer the query."""
        return [
            Command(
                "Recent clips", catalog.title_of(clip), "film", lambda clip=clip: self._play(clip),
                note=f"{catalog.game_of(clip)}, {catalog.when_short(clip)}",
            )
            for clip in search(self.library_page.library, query)[:6]
        ]  # fmt: skip

    def _apply_hotkeys(self) -> None:
        shortcuts = self.cfg.get("shortcuts", {})
        sequences = {action: str(shortcuts.get(action, "")).strip() for action in HOTKEY_LABELS}
        self._applied_sequences = sequences
        self.hotkeys.apply(bool(shortcuts.get("global_enabled", False)), sequences)

    def _on_hotkeys_changed(self) -> None:
        self.settings_page.update_hotkeys(
            self.hotkeys.summary() if self.hotkeys.enabled else "",
            self.hotkeys.states,
            getattr(self, "_applied_sequences", {}),
            self.hotkeys.enabled,
        )
        self._update_status_widgets()

    def _hotkey_lines(self) -> list[str]:
        lines = [self.hotkeys.summary()]
        for action, label in SHORTCUT_LABELS.items():
            sequence = key_text(str(self.cfg.get("shortcuts", {}).get(action, ""))) or "(not set)"
            state = self.hotkeys.states.get(action)
            status = f"{state.status}: {state.detail}" if state and state.detail else (state.status if state else "in-app")
            lines.append(f"{label:<30} {sequence:<18} {status}")
        return lines

    def _set_eco(self, on: bool) -> None:
        """Record only while a game runs, so that the graphics card rests on the desktop."""
        recorder = self.cfg["recorder"]
        before = bool(recorder.get("only_record_when_gaming"))
        if on == before or self._daemon_busy:
            self._update_status_widgets()  # puts the switch back
            return
        recorder["only_record_when_gaming"] = on
        try:
            save_config(self.cfg)
        except OSError as exc:
            recorder["only_record_when_gaming"] = before
            self._update_status_widgets()
            self._warn("Couldn't save settings", str(exc))
            return
        if self.settings_page.is_dirty():
            self.settings_page.s_eco.setChecked(on)
        else:
            self.settings_page.load(self.cfg)
        if self._status is not None or self._starting:
            self._restart_daemon()
        else:
            self._update_status_widgets()
        self._notify("Clipz now records only while you play." if on else "Clipz now records all the time.", "success")

    def _turn_on_hotkeys(self) -> None:
        """One click from "only works in Clipz" to "works inside games"."""
        self.cfg["shortcuts"]["global_enabled"] = True
        try:
            save_config(self.cfg)
        except OSError as exc:
            self._warn("Couldn't save settings", str(exc))
            return
        if self.settings_page.is_dirty():
            self.settings_page.s_global.setChecked(True)
        else:
            self.settings_page.load(self.cfg)
        self._apply_hotkeys()
        self._apply_options()
        self._update_status_widgets()
        states = self.hotkeys.states.values()
        problems = [state.detail for state in states if state.status in {"conflict", "error"}]
        if problems:
            self._notify(problems[0], "error", 8000)
        elif any(state.status == "active" for state in states):
            self._notify("Your hotkeys now work inside games.", "success")
        else:  # the desktop still wants a confirmation, or cannot do it at all
            self._notify(self.hotkeys.summary(), "info", 8000)

    def _decline_hotkeys(self) -> None:
        self._ui_settings.setValue("hotkey_offer_declined", True)
        self._update_status_widgets()

    def _on_panel_hotkeys(self) -> None:
        if self.cfg["shortcuts"].get("global_enabled"):
            self._open_settings_section("shortcuts")
        else:
            self._turn_on_hotkeys()

    def _toggle_overlay(self) -> None:
        self.overlay.toggle()

    def _on_overlay_action(self, action: str) -> None:
        if action in {"save", "save_30s"}:
            self._save_from_overlay(30 if action == "save_30s" else None)
        elif action == "screenshot":
            self.overlay.prepare_screenshot(self._take_screenshot)
        elif action == "toggle_replay":
            self._toggle_daemon()
        elif action in {"open_app", "open_clips", "open_settings"}:
            self.overlay.dismiss()
            if action == "open_settings":
                self._show_page(_PAGE_SETTINGS)
            elif action == "open_clips":
                self._go("clips")
            self.show_window()
        else:
            self._run_action(action)

    def _on_overlay_clip(self, clip: dict[str, Any]) -> None:
        self.overlay.dismiss()
        self.show_window()
        self._play(clip)

    def _save_from_overlay(self, seconds: int | None) -> None:
        """The clip should end when the overlay opened, not show the overlay itself."""
        if save_from_overlay(seconds, self.overlay.opened_at, game=self.overlay.current_game()):
            self._expect_clip()
            self._notify("Saving your clip", action="save_30s" if seconds == 30 else "save_clip")
        else:
            self._notify("The replay buffer is off. Turn it on first.", "error", 5000)

    def _poll_overlay_event(self) -> None:
        if not self.cfg.get("overlay", {}).get("show_auto_clip_events", True):
            return
        try:
            event = read_auto_clip_event()
        except (OSError, ValueError):
            return
        if event is None:
            return
        timestamp = float(event["timestamp"])
        if timestamp <= self._overlay_last_timestamp:
            return
        self._overlay_last_timestamp = timestamp
        self._expect_clip()
        self.overlay.show_auto_clip_event(str(event.get("game", "")), str(event.get("label", "Highlight")))

    def _save_clip(self, seconds: int | None) -> None:
        if self.overlay.is_open():
            self._save_from_overlay(seconds)
            return
        if not trigger_save_clip(trigger="Manual", seconds=seconds):
            self._notify("The replay buffer is off. Turn it on first.", "error", 5000)
            return
        self._expect_clip()
        self._notify("Saving your clip", action="save_30s" if seconds == 30 else "save_clip")

    def _take_screenshot(self) -> None:
        self._run_task(
            lambda: take_screenshot(self.cfg),
            lambda path: self._notify("Screenshot saved", "success", action="screenshot"),
            on_error=lambda message: self._notify(f"Screenshot failed: {message[:160]}", "error", 6000),
        )

    def _drop_bookmark(self) -> None:
        # With the overlay open, the window in front is Clipz itself.
        playing = self.overlay.current_game() if self.overlay.is_open() else ""

        def work() -> str:
            game = playing or detect_active_context(self.cfg).game_name
            self.db.add_bookmark(game, "Highlight")
            return canonical_game(game)

        def done(game: str) -> None:
            self.overlay.set_bookmarks(self.db.list_bookmarks(limit=200))
            self._notify(f"Bookmark added in {game}", "success", action="bookmark")

        self._run_task(
            work,
            done,
            on_error=lambda message: self._notify(f"Couldn't add a bookmark: {message[:160]}", "error", 6000),
        )

    def _toggle_recording_shortcut(self) -> None:
        if toggle_regular_recording():
            self._notify("Recording started or stopped", "success", action="toggle_recording")
        else:
            self._notify("The replay buffer is off. Turn it on first.", "error", 5000)

    # ------------------------------------------------------------------ games

    def _auto_setup_games(self) -> None:
        """Create or repair supported games' config files (CS2, Dota 2) once at startup."""
        if not self.cfg.get("autoclip", {}).get("auto_install_game_configs", True):
            return
        cfg = self.cfg

        def done(written: list[Any]) -> None:
            if written:
                names = ", ".join(status.name for status, _path in written)
                self._notify(f"Auto-clipping is set up for {names}. Restart the game once to use it.", "success", 7000)
                self.settings_page.refresh_games()

        self._run_task(lambda: integrations.ensure_all(cfg), done, on_error=lambda _m: None)

    # ------------------------------------------------------------------ replay buffer (daemon)

    def _autostart_daemon(self) -> None:
        if not self.cfg["general"].get("autostart_replay", True):
            return
        if daemon.read_daemon_pid() is not None:
            return
        self._start_daemon()

    def _toggle_daemon(self) -> None:
        if self._daemon_busy:
            return
        if self._status is not None or self._starting:
            self._stop_daemon()
        else:
            self._start_daemon()

    def _start_daemon(self) -> None:
        if self._daemon_busy or daemon.read_daemon_pid() is not None:
            return
        problem = recorder_unavailable_reason(self.cfg)
        if problem:
            self._notify(problem, "error", 8000)
            return
        try:
            self._daemon_proc = daemon.spawn_daemon()
        except OSError as exc:
            self._notify(f"The replay buffer could not start: {exc}", "error", 6000)
            return
        self._spawn_time = time.monotonic()
        self._starting = True
        self._notify("Turning on the replay buffer")
        self._update_status_widgets()

    def _stop_daemon(self) -> None:
        self._daemon_busy = True
        previous = self._daemon_proc
        self._daemon_proc = None
        self._starting = False
        self._update_status_widgets()

        def done(stopped: bool) -> None:
            self._daemon_busy = False
            if previous is not None:
                previous.poll()
            if stopped:
                self._notify("The replay buffer is off")
            else:
                self._notify("The replay buffer did not turn off. See Diagnostics for details.", "error", 6000)
            self._tick()

        def failed(message: str) -> None:
            self._daemon_busy = False
            self._notify(f"The replay buffer did not turn off: {message[:160]}", "error", 6000)
            self._tick()

        self._run_task(daemon.stop_daemon, done, on_error=failed)

    def _restart_daemon(self) -> None:
        """Apply new capture / auto-clip settings by restarting the background engine."""
        self._daemon_busy = True
        self._update_status_widgets()

        def work() -> str:
            if daemon.service_is_active():
                subprocess.run(["systemctl", "--user", "restart", "clipz.service"], timeout=30, check=False)
                return "service"
            return "stopped" if daemon.stop_daemon() else "stuck"

        def done(result: str) -> None:
            self._daemon_busy = False
            self._daemon_proc = None
            if result == "stuck":
                self._notify("The replay buffer could not restart with your settings. See Diagnostics for details.", "error", 7000)
            elif result == "stopped":
                self._start_daemon()
            else:
                self._notify("The replay buffer is running with your new settings", "success")

        def failed(message: str) -> None:
            self._daemon_busy = False
            self._notify(f"Couldn't restart the replay buffer: {message[:160]}", "error", 6000)

        self._run_task(work, done, on_error=failed)

    # ------------------------------------------------------------------ live status

    def _tick(self) -> None:
        if self._quitting:
            return
        status = daemon.read_status()
        starting = False
        proc = self._daemon_proc
        if status is None and proc is not None:
            code = proc.poll()
            if code is None:
                starting = time.monotonic() - self._spawn_time < 15.0
            else:
                self._daemon_proc = None
                if code != 0:
                    self._notify("The replay buffer stopped unexpectedly. See Diagnostics for details.", "error", 7000)
        game_changed = bool(playing(status)) != bool(playing(self._status))
        self._status = status
        self._starting = starting
        self._update_status_widgets()
        if game_changed:
            self._sync_live()
        else:
            self._pace()
        since = recording_since(status)
        self.shell.strip.set_recording(None if since is None else time.time() - since)
        self._check_for_new_clips()
        if self.stack.currentIndex() == _PAGE_DIAGNOSTICS:
            self._refresh_diagnostics(rerun=False)

    def _update_status_widgets(self) -> None:
        shortcuts = self.cfg.get("shortcuts", {})
        replay = describe_recorder(self._status, self.cfg, starting=self._starting)
        autoclip = describe_autoclip(self._status, self.cfg)
        hotkeys = describe_hotkeys(self.hotkeys.enabled, self.hotkeys.summary(), self.hotkeys.states)
        running = self._status is not None or self._starting
        headline, _detail, kind = replay
        length = format_span(float(self.cfg["recorder"].get("replay_seconds", 60)))
        game = playing(self._status)
        self.shell.strip.set_state(
            headline, (game or f"last {length}") if kind == "ok" else "", kind, running=running, busy=self._daemon_busy
        )
        self.shell.status_panel.set_status(
            replay, autoclip, hotkeys,
            running=running, busy=self._daemon_busy, global_on=bool(shortcuts.get("global_enabled")),
            eco=bool(self.cfg["recorder"].get("only_record_when_gaming")),
        )  # fmt: skip
        self.settings_page.rules.set_live(game, ((self._status or {}).get("autoclip") or {}).get("source"))
        self.overlay.set_status(self._status, replay, autoclip, running=running, busy=self._daemon_busy)
        self.library_page.set_ready(
            Readiness(
                running=running,
                save_key=str(shortcuts.get("save_clip", "")),
                keys_work_in_games=self.hotkeys.enabled,
                seconds=int(self.cfg["recorder"].get("replay_seconds", 60)),
            )
        )
        declined = str(self._ui_settings.value("hotkey_offer_declined", "")).lower() == "true"
        self.library_page.offer_hotkeys(not shortcuts.get("global_enabled") and not declined)
        if self.tray is not None:
            self.tray_status.setText(f"Replay buffer: {headline.lower()}")
            self.tray_toggle.setText("Turn off the replay buffer" if running else "Turn on the replay buffer")
            self.tray_toggle.setEnabled(not self._daemon_busy)
            self.tray.setToolTip(f"Clipz: {headline.lower()}")

    def _refresh_diagnostics(self, *, rerun: bool) -> None:
        if rerun:
            self.diagnostics_page.set_busy(True)

            def work() -> tuple[str, tuple[str, str, str]]:
                return run_doctor(self.cfg), describe_engine(shutil.which("ffmpeg") or "", recorder_unavailable_reason(self.cfg) or "")

            def done(result: tuple[str, tuple[str, str, str]]) -> None:
                self._doctor_text, self._engine = result
                self.diagnostics_page.set_busy(False)
                self._refresh_diagnostics(rerun=False)

            self._run_task(
                work,
                done,
                on_error=lambda message: (
                    setattr(self, "_doctor_text", f"Checks failed: {message}"),
                    self.diagnostics_page.set_busy(False),
                    self._refresh_diagnostics(rerun=False),
                ),
            )
        report = live_report(self._status, self.cfg, self._hotkey_lines())
        self.diagnostics_page.set_report(f"{report}\n\n{self._doctor_text}")
        self.diagnostics_page.set_log(read_recorder_log_tail(40) or "")
        self.diagnostics_page.set_summary(
            replay=describe_recorder(self._status, self.cfg, starting=self._starting),
            sound=describe_sound(self._status, self.cfg),
            hotkeys=describe_hotkeys(self.hotkeys.enabled, self.hotkeys.summary(), self.hotkeys.states),
            engine=self._engine,
        )

    # ------------------------------------------------------------------ library

    def _start_search(self) -> None:
        self.commands.dismiss()
        if self.isFullScreen():
            self._set_fullscreen(False)
        self.shell.strip.open_search()

    def _on_search(self, text: str) -> None:
        if text:
            self.library_page.show_place("search", query=text)
            if self.stack.currentIndex() != _PAGE_LIBRARY:
                self._show_page(_PAGE_LIBRARY)
        else:
            self.library_page.end_search()

    def _manual_refresh(self) -> None:
        self._fingerprint = self.db.fingerprint()
        self._reload_library()

    def _reload_library(self) -> None:
        clips = self.db.list_clips(limit=1_000_000)
        self.art.forget_except({int(clip["id"]) for clip in clips})
        page = self.library_page
        page.set_clips(clips)
        self.shell.rail.set_games(page.library.games())
        self.settings_page.rules.set_played(name for name, _count in page.library.games())
        self.overlay.set_library(page.library)
        self.overlay.set_bookmarks(self.db.list_bookmarks(limit=200))
        used = sum(int(clip.get("size_bytes") or 0) for clip in clips)
        self.shell.status_panel.set_storage(used, float(self.cfg["general"]["max_storage_gb"]))
        if self.selected_id is not None:
            current = page.find(self.selected_id)
            if current is None:
                self._clip_gone()
            else:
                self.editor_page.load_clip(current)  # same clip: only refreshes the details
                self._refresh_neighbours()
        if self._fingerprint is None:
            self._fingerprint = self.db.fingerprint()

    def _check_for_new_clips(self) -> None:
        fingerprint = self.db.fingerprint()
        if fingerprint == self._fingerprint:
            return
        previous = self._fingerprint
        self._fingerprint = fingerprint
        self._reload_library()
        if previous is not None and fingerprint[1] > previous[1] and self.library_page.library.clips:
            newest = self.library_page.library.clips[0]
            if catalog.is_manual(newest):
                self._notify("Clip saved", "success", 4500)
            else:  # the overlay has already announced it over the game
                name = catalog.event_title(catalog.base_trigger(newest))
                self.toast.show_message(f"{name} saved from {catalog.game_of(newest)}", "success", 4500)

    def _selected(self) -> dict[str, Any] | None:
        return self.db.get_clip(self.selected_id) if self.selected_id is not None else None

    def _escape(self) -> None:
        """One step back, whatever is on top."""
        if self.overlay.is_open():
            self.overlay.dismiss()
        elif self.commands.isVisible():
            self.commands.dismiss()
        elif self.shell.status_panel.isVisible():
            self.shell.status_panel.dismiss()
        elif self.isFullScreen():
            self._set_fullscreen(False)
        elif self.stack.currentIndex() == _PAGE_EDITOR:
            self._show_page(_PAGE_LIBRARY)
        elif self.shell.strip.search.text():
            self.shell.strip.close_search()

    def _play(self, clip: dict[str, Any]) -> None:
        self._open_in_editor(clip, autoplay=True)

    def _edit(self, clip: dict[str, Any]) -> None:
        """Open the clip ready to be cut, without starting it."""
        self.editor_page.open_tool("cut")
        self._open_in_editor(clip, autoplay=False)

    def _open_in_editor(self, clip: dict[str, Any], *, autoplay: bool) -> None:
        current = self.db.get_clip(int(clip["id"])) or clip
        self.selected_id = int(current["id"])
        self.library_page.release()
        self.editor_page.load_clip(current, autoplay=autoplay)
        self._refresh_neighbours()
        self._show_page(_PAGE_EDITOR)
        self._mark_seen(current)

    def _mark_seen(self, clip: dict[str, Any]) -> None:
        """You have watched it, here or in the overlay, so it no longer counts as new."""
        if not float(clip.get("viewed_at") or 0.0):
            self.db.update_clip(int(clip["id"]), viewed_at=time.time())
            self._reload_library()

    def _neighbours(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The clips saved before and after the open one in the same game."""
        library = self.library_page.library
        clip = self.library_page.find(self.selected_id) if self.selected_id is not None else None
        if clip is None:
            return None, None
        order = library.of_game(catalog.game_of(clip))[::-1]
        index = next(i for i, other in enumerate(order) if other is clip)
        before = order[index - 1] if index else None
        after = order[index + 1] if index + 1 < len(order) else None
        return before, after

    def _refresh_neighbours(self) -> None:
        before, after = self._neighbours()
        clip = self.library_page.find(self.selected_id) if self.selected_id is not None else None
        same_session = bool(
            clip
            and after
            and float(after.get("created_at") or 0) - float(clip.get("created_at") or 0) <= catalog.SESSION_GAP_SECONDS
        )
        self.editor_page.set_neighbours(before, after, continues=same_session)
        if clip is not None:
            library = self.library_page.library
            session = library.session_of(clip).clips[::-1]
            shown = {int(other["id"]) for other in session}
            first = float(session[-1].get("created_at") or 0.0)
            older = [
                other for other in library.of_game(catalog.game_of(clip))
                if int(other["id"]) not in shown and float(other.get("created_at") or 0.0) < first
            ]  # fmt: skip
            self.editor_page.set_session(session, older)

    def _open_neighbour(self, direction: int) -> None:
        before, after = self._neighbours()
        clip = after if direction > 0 else before
        if clip is not None:
            self._open_in_editor(clip, autoplay=True)

    def _clip_gone(self) -> None:
        """The open clip was deleted or removed from the library."""
        self.selected_id = None
        self.editor_page.unload()
        if self.stack.currentIndex() == _PAGE_EDITOR:
            self._show_page(_PAGE_LIBRARY)

    def _clip_context_menu(self, clip: dict[str, Any], position: QtCore.QPoint) -> None:
        menu = QtWidgets.QMenu(self)
        menu.addAction("Play", lambda: self._play(clip))
        menu.addAction("Edit", lambda: self._edit(clip))
        menu.addSeparator()
        kept = bool(clip.get("favorite"))
        menu.addAction("Remove from favorites" if kept else "Add to favorites", lambda: self._toggle_favorite(clip))
        menu.addAction("Show in folder", lambda: self._show_in_folder(clip))
        menu.addSeparator()
        menu.addAction("Delete clip", lambda: self._delete_selected(clip))
        menu.exec(position)

    def _play_external(self) -> None:
        clip = self._selected()
        if not clip:
            return
        path = Path(str(clip["filepath"]))
        if not path.is_file():
            self._notify("That file is no longer on disk.", "error", 5000)
            return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path)))

    def _show_in_folder(self, clip: dict[str, Any] | None = None) -> None:
        clip = clip or self._selected()
        if clip:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(Path(str(clip["filepath"])).parent)))

    def _open_clips_folder(self) -> None:
        folder = expand_path(str(self.cfg["general"]["clips_dir"]))
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._notify(f"Can't open the clips folder: {exc}", "error", 6000)
            return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(folder)))

    def _toggle_favorite(self, clip: dict[str, Any] | None = None) -> None:
        clip = self.db.get_clip(int(clip["id"])) if clip else self._selected()
        if not clip:
            return
        keep = not bool(clip.get("favorite"))
        self.db.update_clip(int(clip["id"]), favorite=keep)
        self._fingerprint = self.db.fingerprint()
        self._reload_library()
        self._notify("Added to favorites" if keep else "Removed from favorites", "success", 2200)

    def _save_tags(self, tags: str) -> None:
        clip = self._selected()
        if clip:
            self.db.update_clip(int(clip["id"]), tags=tags)
            self._notify("Tags saved", "success", 2200)

    def _delete_selected(self, clip: dict[str, Any] | None = None) -> None:
        clip = self.db.get_clip(int(clip["id"])) if clip else self._selected()
        if not clip:
            return
        name = catalog.title_of(clip)
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Delete clip")
        box.setText(f"Delete “{name}” from {catalog.when(clip)}?")
        box.setInformativeText(f"{clip['filename']} is removed from your disk. This can't be undone.")
        remove = box.addButton("Delete clip", QtWidgets.QMessageBox.ButtonRole.DestructiveRole)
        keep = box.addButton("Keep it", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.exec()
        if box.clickedButton() is not remove:
            return
        clip_id = int(clip["id"])
        is_open = clip_id == self.selected_id
        # Every player must let go of the file before it can be deleted.
        self.library_page.release(clip_id)
        if is_open:
            self.editor_page.release_file()
        removed = self.db.delete_clip(clip_id) or {}
        problem = ""
        for file in (Path(removed[key]) for key in ("thumbnail_path", "filepath") if removed.get(key)):
            try:
                remove_file(file)
            except OSError as exc:
                problem = f"Removed from the library, but {file.name} is still on disk: {exc}"
        if is_open:
            self._clip_gone()
        self._fingerprint = self.db.fingerprint()
        self._reload_library()
        if problem:
            self._notify(problem, "error", 7000)
        else:
            self._notify("Clip deleted")

    # ------------------------------------------------------------------ clip tools

    def _add_export(self, path: Path, parent: dict[str, Any], trigger: str, marks: list[tuple[float, str]]) -> None:
        """Put an exported video into the library. Runs in the thread that made it."""
        info = probe_media(path)
        thumb = generate_thumbnail(path)
        self.db.add_clip(
            filepath=path,
            game=str(parent["game"]),
            trigger_type=trigger,
            duration_sec=info.duration_sec,
            size_bytes=info.size_bytes,
            width=info.width,
            height=info.height,
            fps=info.fps,
            audio_tracks=info.audio_tracks,
            thumbnail_path=str(thumb) if thumb else "",
            marks=marks,
            viewed_at=time.time(),  # you just made it, so it isn't new to you
        )

    @staticmethod
    def _derived_path(clip: dict[str, Any], tag: str, extension: str) -> Path:
        """A new file next to the clip that never overwrites an earlier export."""
        source = Path(str(clip["filepath"]))
        stem = f"{source.stem}_{tag}" if tag else source.stem
        candidate = source.with_name(f"{stem}{extension}")
        number = 2
        while candidate.exists():
            candidate = source.with_name(f"{stem}_{number}{extension}")
            number += 1
        return candidate

    def _export(self, edit: Edit, output: Output) -> None:
        """Make a new file from the open clip. One at a time, because each takes everything the processor has."""
        clip = self._selected()
        if not clip or self._export_job is not None:
            return
        clip_id = int(clip["id"])
        if output.kind == "video" and output.max_mb and edit.untouched():
            tag, trigger = f"{output.max_mb}MB", f"Compressed{output.max_mb}MB"
        elif edit.is_trim() and not output.max_mb and not output.lines:
            tag, trigger = "trimmed", "Trimmed"
        else:
            tag, trigger = "edited", "Edited"
        target = self._derived_path(clip, "" if edit.untouched() and output.kind != "video" else tag, output.suffix())
        marks = edit.moved_marks(catalog.marks(clip))
        keep = (lambda path: self._add_export(path, clip, trigger, marks)) if output.kind == "video" else None
        job = ExportJob(Path(str(clip["filepath"])), edit, target, output, keep, self)

        def saved(path: str) -> None:
            self.editor_page.show_export(clip_id, path)
            self._notify(f"Exported {Path(path).name}", "success", 5000)

        self._start_export(job, saved)

    def _make_reel(self, clips: list[dict[str, Any]]) -> None:
        """One video with the plays of a whole session."""
        if self._export_job is not None:
            self._notify("Another export is still running. Try again when it is done.")
            return
        reel = reel_of(clips)
        files = {part.path for part in reel.parts}
        if len(files) < 2:
            self._notify("A highlight reel needs at least two clips that are still on the disk.", "error", 5000)
            return
        first = next(clip for clip in clips if str(Path(str(clip["filepath"]))) == reel.parts[0].path)
        named = Path(reel.parts[0].path).with_name(f"{sanitize_segment(catalog.game_of(first))}.mp4")
        target = self._derived_path({"filepath": named}, "highlight_reel", ".mp4")  # named after the game, not the first play
        keep = lambda path: self._add_export(path, first, "Edited", [])  # noqa: E731
        job = ExportJob(Path(str(first["filepath"])), reel, target, Output(), keep, self)

        def saved(path: str) -> None:
            self._notify("Your highlight reel is ready", "success", 5000)
            if self.isActiveWindow() and self.stack.currentIndex() == _PAGE_LIBRARY:  # never start playing next to a game
                self._open_export(path)

        self._start_export(job, saved)
        self._notify(f"Making a highlight reel from {len(files)} clips", duration_ms=6000)

    def _start_export(self, job: ExportJob, done: Callable[[str], None]) -> None:
        self._export_job = job
        editor = self.editor_page
        editor.set_exporting(True)

        def saved(path: str) -> None:
            self._fingerprint = self.db.fingerprint()
            self._reload_library()
            done(path)

        def over() -> None:
            """The thread has ended, whatever came of it."""
            self._export_job = None
            editor.set_exporting(False)
            job.deleteLater()

        job.progressed.connect(editor.set_export_progress)
        job.finished.connect(over)
        job.saved.connect(saved)
        job.failed.connect(lambda message: self._warn("The export didn't work", message))
        job.stopped.connect(lambda: self._notify("Export stopped"))
        job.start()

    def _stop_export(self) -> None:
        if self._export_job is not None:
            self._export_job.cancel()

    def _save_frame(self, seconds: float) -> None:
        """One frame of the recording as a picture, in full quality."""
        clip = self._selected()
        if not clip:
            return
        clip_id = int(clip["id"])
        duration = float(clip.get("duration_sec") or 0.0)
        if duration > 0.1:
            seconds = min(seconds, duration - 0.1)  # a frame exactly at the end does not exist
        target = self._derived_path(clip, f"frame_{int(seconds * 1000)}ms", ".png")
        self._run_task(
            lambda: extract_frame(Path(str(clip["filepath"])), seconds, target),
            lambda path: self._picture_saved(clip_id, path),
        )

    def _save_picture(self, picture: QtGui.QImage, seconds: float) -> None:
        """What the edit looks like at this moment."""
        clip = self._selected()
        if not clip:
            return
        target = self._derived_path(clip, f"frame_{int(seconds * 1000)}ms", ".png")
        if picture.isNull() or not picture.save(str(target), "PNG"):
            self._notify(f"Couldn't save {target.name}. Is the disk full?", "error", 6000)
        else:
            self._picture_saved(int(clip["id"]), target)

    def _picture_saved(self, clip_id: int, path: Path) -> None:
        self.editor_page.show_export(clip_id, str(path))
        self._notify("Picture saved", "success")

    def _copy_export(self, path: str) -> None:
        """Copy the file itself, so that it can be pasted into a chat or a folder."""
        if not Path(path).is_file():
            self._notify("That file is no longer on the disk.", "error", 5000)
            return
        data = QtCore.QMimeData()
        data.setUrls([QtCore.QUrl.fromLocalFile(path)])
        QtWidgets.QApplication.clipboard().setMimeData(data)
        self._notify("Copied. Paste it into a chat.", "success")

    def _rename_clip(self, new_name: str) -> None:
        clip = self._selected()
        if not clip:
            return
        if not new_name.strip():
            self._notify("Type a new file name first.", "error", 3000)
            return
        source = Path(str(clip["filepath"]))
        if new_name.lower().endswith(source.suffix.lower()):
            new_name = new_name[: -len(source.suffix)]  # the extension is kept automatically
        destination = source.with_name(f"{sanitize_segment(new_name, max_len=120)}{source.suffix}")
        if destination == source:
            self._notify("That is already the file name.", duration_ms=2500)
            return
        if destination.exists():
            self._notify(f"{destination.name} already exists.", "error", 5000)
            return
        self.editor_page.release_file()  # the player must let go before the file moves
        try:
            source.rename(destination)
        except OSError as exc:
            self._notify(f"Couldn't rename: {exc}", "error", 6000)
            self.editor_page.load_clip(clip)
            return
        self.db.update_clip(int(clip["id"]), filepath=destination)
        self._fingerprint = self.db.fingerprint()
        self._reload_library()
        self.editor_page.load_clip(self.db.get_clip(int(clip["id"])) or clip)
        self._notify(f"Renamed to {destination.name}", "success")

    def _open_export(self, path: str) -> None:
        if not path:
            return
        found = self.db.get_clip_by_path(Path(path))
        if found:
            self._open_in_editor(found, autoplay=True)
        else:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    def _show_export_in_folder(self, path: str) -> None:
        if path:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(Path(path).parent)))

    # ------------------------------------------------------------------ settings

    def _run_cleanup(self) -> None:
        limit = float(self.cfg["general"]["max_storage_gb"])
        self._run_task(
            lambda: enforce_storage_quota(self.db, limit),
            self._after_cleanup,
            on_error=lambda message: self._notify(f"Cleanup failed: {message[:160]}", "error", 6000),
        )

    def _after_cleanup(self, removed: list[dict[str, Any]]) -> None:
        self._fingerprint = self.db.fingerprint()
        self._reload_library()
        if removed:
            self._notify(f"Cleanup removed {len(removed)} old clip{'s' if len(removed) != 1 else ''}", "success")
        else:
            self._notify("Nothing to clean up. The library is under its limit.")

    def _save_settings(self) -> None:
        problem = self.settings_page.validate()
        if problem:
            self._warn(*problem)
            return
        previous = self.cfg
        updated = self.settings_page.collect()
        try:
            save_config(updated)
        except OSError as exc:
            self._warn("Couldn't save settings", str(exc))
            return
        self.cfg = updated
        forget_unused(updated)

        try:
            autostart.set_enabled(self.settings_page.login_autostart_enabled())
        except OSError as exc:
            self._notify(f"Couldn't update the login autostart entry: {exc}", "error", 6000)

        self._apply_options()
        self._build_shortcuts()
        self._apply_hotkeys()

        restart = (
            previous.get("recorder") != updated.get("recorder")
            or previous.get("autoclip") != updated.get("autoclip")
            or previous.get("general", {}).get("staging_dir") != updated.get("general", {}).get("staging_dir")
        )
        self.settings_page.load(self.cfg)
        self.settings_page.refresh_games()
        QtCore.QTimer.singleShot(6000, self.settings_page.refresh_games)  # after the engine rewrote any configs
        self._reload_library()
        self._update_status_widgets()

        problems = [
            f"{SHORTCUT_LABELS.get(action, action)}: {state.detail}"
            for action, state in self.hotkeys.states.items()
            if state.status in {"conflict", "error"}
        ]
        engine_alive = self._status is not None or self._starting
        if restart and engine_alive:
            self._restart_daemon()
        if problems:
            self._notify("Settings saved. " + problems[0], "error", 8000)
        elif restart and engine_alive:
            self._notify("Settings saved. The replay buffer restarts to use them.", "success", 4500)
        else:
            self._notify("Settings saved", "success", 2600)

    # ------------------------------------------------------------------ tray and lifecycle

    def _on_tray_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if IS_MACOS:
            return  # a click on the menu bar icon already opens its menu
        if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger:
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self.show_window()

    def request_quit(self) -> None:
        self._quit_app()

    def _quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._force_quit = True
        self.overlay.shutdown()
        self.hotkeys.shutdown()
        proc = self._daemon_proc
        if proc is not None and proc.poll() is None:
            # Only an engine this window started is stopped; a systemd-managed one keeps running. Ask it to
            # shut down properly (it stops the recorder); a hard kill would orphan ffmpeg on Windows.
            try:
                daemon.stop_path().write_text("stop", encoding="utf-8")
                proc.wait(timeout=12)
            except (OSError, subprocess.TimeoutExpired):
                proc.terminate()
        if self._export_job is not None:
            self._export_job.cancel()
            self._export_job.wait(20000)
        for worker in list(self._workers):
            worker.wait(20000)  # never exit with a thread still running
        self.library_page.release()
        self.editor_page.shutdown()
        self.settings_page.shutdown()
        self.art.shutdown()
        self.games.shutdown()
        self._remember_geometry()
        QtWidgets.QApplication.quit()

    def _remember_geometry(self) -> None:
        if not self.isFullScreen():
            self._ui_settings.setValue("geometry", self.saveGeometry())

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        self._set_fullscreen(False)
        self._remember_geometry()
        if (
            self.tray is not None
            and not self._force_quit
            and not QtWidgets.QApplication.instance().isSavingSession()  # never block a logout
            and self.cfg["general"].get("close_to_tray", True)
        ):
            self.hide()
            event.ignore()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage(
                    "Clipz is still running",
                    "Hotkeys and auto-clipping keep working. To quit, use this icon's menu.",
                    QtWidgets.QSystemTrayIcon.MessageIcon.Information,
                    4000,
                )
            return
        self._quit_app()
        super().closeEvent(event)
