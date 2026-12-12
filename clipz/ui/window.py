"""Main application window: navigation, replay-buffer control, library, settings and tray."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import __version__, autostart, daemon, integrations
from ..config import expand_path, load_config, save_config
from ..db import ClipDatabase
from ..detector import detect_active_context
from ..doctor import run_doctor
from ..global_shortcuts import HOTKEY_LABELS, GlobalHotkeys
from ..namer import sanitize_segment
from ..overlay import read_auto_clip_event
from ..recorder import (
    read_recorder_log_tail,
    recorder_unavailable_reason,
    take_screenshot,
    toggle_regular_recording,
    trigger_save_clip,
)
from ..tools import (
    compress_for_target_size,
    enforce_storage_quota,
    export_gif,
    extract_frame,
    generate_thumbnail,
    probe_media,
    process_audio_tracks,
    remove_segment,
    trim_clip,
)
from . import icons
from .diagnostics_page import DiagnosticsPage
from .editor_page import EditorPage
from .library_page import LibraryPage
from .overlay_window import GameOverlay
from .settings_page import SHORTCUT_LABELS, SettingsPage
from .status import describe_autoclip, describe_hotkeys, describe_recorder, live_report
from .widgets import StatusDot, Toast, repolish

Qt = QtCore.Qt

_PAGE_LIBRARY, _PAGE_EDITOR, _PAGE_SETTINGS, _PAGE_DIAGNOSTICS = 0, 1, 2, 3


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
        self.setMinimumSize(1100, 680)
        self._ui_settings = QtCore.QSettings("Clipz", "Clipz")
        geometry = self._ui_settings.value("geometry")
        if isinstance(geometry, QtCore.QByteArray):
            self.restoreGeometry(geometry)

        self.cfg = load_config()
        self.db = ClipDatabase()
        self._filter = "all"
        self._search = ""
        self.selected_id: int | None = None
        self._workers: list[TaskWorker] = []
        self._daemon_proc: subprocess.Popen[bytes] | None = None
        self._spawn_time = 0.0
        self._daemon_busy = False
        self._status: dict[str, Any] | None = None
        self._starting = False
        self._fingerprint: tuple[int, int, int] | None = None
        self._doctor_text = "Running checks…"
        self._force_quit = False
        self._quitting = False
        self._tray_hint_shown = False
        self._overlay_last_timestamp = time.time()
        self.shortcuts: list[QtGui.QShortcut] = []
        self.tray: QtWidgets.QSystemTrayIcon | None = None

        self._build_ui()
        self.toast = Toast(self.centralWidget())
        self.overlay_window = GameOverlay()
        self.overlay_window.action_requested.connect(self._handle_overlay_action)
        self.overlay_window.set_corner(str(self.cfg["overlay"]["corner"]))

        self.hotkeys = GlobalHotkeys(self)
        self.hotkeys.activated.connect(self._run_action)
        self.hotkeys.changed.connect(self._on_hotkeys_changed)

        self._build_tray()
        self.settings_page.load(self.cfg)
        self.settings_page.refresh_games()
        self._build_shortcuts()
        self._apply_hotkeys()
        self._reload_library()
        self._tick()
        self._refresh_diagnostics(rerun=True)
        if self.cfg["overlay"]["show_on_start"]:
            self.overlay_window.show_on_start()

        self._tick_timer = QtCore.QTimer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start(2000)
        self._overlay_timer = QtCore.QTimer(self)
        self._overlay_timer.timeout.connect(self._poll_overlay_event)
        self._overlay_timer.start(700)
        QtCore.QTimer.singleShot(800, self._autostart_daemon)
        QtCore.QTimer.singleShot(1500, self._auto_setup_games)

    # ------------------------------------------------------------------ UI construction

    def _build_ui(self) -> None:
        root = QtWidgets.QWidget()
        self.setCentralWidget(root)
        layout = QtWidgets.QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())

        self.stack = QtWidgets.QStackedWidget()
        self.library_page = LibraryPage()
        self.editor_page = EditorPage()
        self.settings_page = SettingsPage()
        self.diagnostics_page = DiagnosticsPage()
        self.stack.addWidget(self.library_page)
        self.stack.addWidget(self.editor_page)
        self.stack.addWidget(self.settings_page)
        self.stack.addWidget(self.diagnostics_page)
        layout.addWidget(self.stack, 1)

        page = self.library_page
        page.search_changed.connect(self._on_search)
        page.filter_changed.connect(self._on_filter)
        page.refresh_requested.connect(self._manual_refresh)
        page.folder_requested.connect(self._open_clips_folder)
        page.save_requested.connect(lambda: self._save_clip(None))
        page.clip_selected.connect(lambda clip: self._open_in_editor(clip, autoplay=True))
        page.clip_context.connect(self._clip_context_menu)
        editor = self.editor_page
        editor.back_requested.connect(lambda: self._show_page(_PAGE_LIBRARY))
        editor.clip_chosen.connect(self._open_clip_id)
        editor.external_play_requested.connect(self._play_external)
        editor.favorite_requested.connect(self._toggle_favorite)
        editor.folder_requested.connect(self._show_in_folder)
        editor.delete_requested.connect(self._delete_selected)
        editor.trim_requested.connect(self._do_trim)
        editor.cut_requested.connect(self._do_cut)
        editor.compress_requested.connect(self._do_compress)
        editor.gif_requested.connect(self._do_gif)
        editor.frame_requested.connect(self._do_frame)
        editor.audio_requested.connect(self._do_audio)
        editor.tags_requested.connect(self._save_tags)
        editor.rename_requested.connect(self._rename_clip)
        editor.open_export_requested.connect(self._open_export)
        editor.export_folder_requested.connect(self._show_export_in_folder)

        self.settings_page.save_requested.connect(self._save_settings)
        self.settings_page.cleanup_requested.connect(self._run_cleanup)
        self.settings_page.notify.connect(self._notify)
        self.diagnostics_page.rerun_requested.connect(lambda: self._refresh_diagnostics(rerun=True))

    def _build_sidebar(self) -> QtWidgets.QFrame:
        sidebar = QtWidgets.QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(248)
        column = QtWidgets.QVBoxLayout(sidebar)
        column.setContentsMargins(18, 22, 18, 18)
        column.setSpacing(10)

        brand = QtWidgets.QHBoxLayout()
        brand.setSpacing(10)
        logo = QtWidgets.QLabel()
        logo.setPixmap(self.app_icon.pixmap(QtCore.QSize(34, 34)))
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(0)
        name = QtWidgets.QLabel("Clipz")
        name.setObjectName("brandTitle")
        version = QtWidgets.QLabel(f"v{__version__} · 100% local")
        version.setObjectName("brandVersion")
        titles.addWidget(name)
        titles.addWidget(version)
        brand.addWidget(logo)
        brand.addLayout(titles)
        brand.addStretch()
        column.addLayout(brand)
        column.addSpacing(10)

        status = QtWidgets.QFrame()
        status.setObjectName("sideStatus")
        status_layout = QtWidgets.QVBoxLayout(status)
        status_layout.setContentsMargins(14, 12, 14, 12)
        status_layout.setSpacing(4)
        status_head = QtWidgets.QHBoxLayout()
        status_head.setSpacing(4)
        self.side_dot = StatusDot(9)
        self.side_title = QtWidgets.QLabel("Replay buffer")
        self.side_title.setObjectName("sideStatusTitle")
        status_head.addWidget(self.side_dot)
        status_head.addWidget(self.side_title, 1)
        self.side_detail = QtWidgets.QLabel("")
        self.side_detail.setObjectName("sideStatusDetail")
        self.side_detail.setWordWrap(True)
        self.side_detail.setMinimumHeight(30)
        self.side_detail.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.btn_daemon = QtWidgets.QPushButton("Start replay buffer")
        self.btn_daemon.setProperty("primary", "true")
        self.btn_daemon.clicked.connect(self._toggle_daemon)
        status_layout.addLayout(status_head)
        status_layout.addWidget(self.side_detail)
        status_layout.addSpacing(4)
        status_layout.addWidget(self.btn_daemon)
        column.addWidget(status)
        column.addSpacing(8)

        self.nav_group = QtWidgets.QButtonGroup(self)
        self.nav_group.setExclusive(True)
        for index, (label, glyph) in enumerate(
            (("Library", "library"), ("Editor", "scissors"), ("Settings", "settings"), ("Diagnostics", "pulse"))
        ):
            button = QtWidgets.QPushButton(label)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setChecked(index == 0)
            button.setIcon(icons.icon(glyph, "#a3a3b0", 19, "#ffffff"))
            button.setIconSize(QtCore.QSize(19, 19))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.nav_group.addButton(button, index)
            button.clicked.connect(lambda _checked=False, i=index: self._show_page(i))
            column.addWidget(button)

        column.addStretch()
        caption = QtWidgets.QLabel("QUICK ACTIONS")
        caption.setObjectName("sectionCaption")
        column.addWidget(caption)
        save = QtWidgets.QPushButton("  Save replay")
        save.setProperty("primary", "true")
        save.setIcon(icons.icon("save", "#ffffff", 18))
        save.setIconSize(QtCore.QSize(18, 18))
        save.setMinimumHeight(40)
        save.clicked.connect(lambda: self._save_clip(None))
        column.addWidget(save)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        last30 = QtWidgets.QPushButton("Last 30s")
        last30.clicked.connect(lambda: self._save_clip(30))
        shot = QtWidgets.QPushButton("  Shot")
        shot.setIcon(icons.icon("camera", "#a3a3b0", 16))
        shot.setIconSize(QtCore.QSize(16, 16))
        shot.clicked.connect(self._take_screenshot)
        row.addWidget(last30, 1)
        row.addWidget(shot, 1)
        column.addLayout(row)
        bar = QtWidgets.QPushButton("  Game bar")
        bar.setProperty("ghost", "true")
        bar.setIcon(icons.icon("gamepad", "#a3a3b0", 18))
        bar.setIconSize(QtCore.QSize(18, 18))
        bar.clicked.connect(self._toggle_overlay)
        column.addWidget(bar)
        return sidebar

    def _build_tray(self) -> None:
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QtWidgets.QSystemTrayIcon(self.app_icon, self)
        self.tray.setToolTip("Clipz — local game clipper")
        menu = QtWidgets.QMenu()
        menu.addAction("Open Clipz", self.show_window)
        menu.addSeparator()
        self.tray_status = menu.addAction("Replay buffer: stopped")
        self.tray_status.setEnabled(False)
        self.tray_toggle = menu.addAction("Start replay buffer", self._toggle_daemon)
        menu.addSeparator()
        menu.addAction("Save replay", lambda: self._save_clip(None))
        menu.addAction("Save last 30 seconds", lambda: self._save_clip(30))
        menu.addAction("Take screenshot", self._take_screenshot)
        menu.addAction("Toggle continuous recording", self._toggle_recording_shortcut)
        menu.addAction("Drop bookmark", self._drop_bookmark)
        menu.addAction("Toggle game bar", self._toggle_overlay)
        menu.addSeparator()
        menu.addAction("Quit Clipz", self._quit_app)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    # ------------------------------------------------------------------ small helpers

    def _notify(self, message: str, kind: str = "info", duration_ms: int = 3800) -> None:
        self.toast.show_message(message, kind, duration_ms)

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

        def _ok(result: Any) -> None:
            _cleanup()
            on_done(result)

        def _err(message: str) -> None:
            _cleanup()
            if on_error is not None:
                on_error(message)
            else:
                self._warn("Clipz", message)

        worker.succeeded.connect(_ok)
        worker.failed.connect(_err)
        worker.start()

    def _show_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        button = self.nav_group.button(index)
        if button:
            button.setChecked(True)
        if index == _PAGE_DIAGNOSTICS:
            self._refresh_diagnostics(rerun=True)

    def show_window(self) -> None:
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
        _register("Ctrl+F", lambda: (self._show_page(_PAGE_LIBRARY), self.library_page.search.setFocus()))
        _register("F5", self._manual_refresh)
        _register("Esc", self._escape)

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
            sequence = str(self.cfg.get("shortcuts", {}).get(action, "")) or "(not set)"
            state = self.hotkeys.states.get(action)
            status = f"{state.status}: {state.detail}" if state and state.detail else (state.status if state else "in-app")
            lines.append(f"{label:<30} {sequence:<18} {status}")
        return lines

    def _toggle_overlay(self) -> None:
        self.overlay_window.toggle()

    def _handle_overlay_action(self, action: str) -> None:
        if action == "save":
            self._save_clip(None)
        elif action == "screenshot":
            self._take_screenshot()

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
        self.overlay_window.show_auto_clip_event(str(event.get("game", "")), str(event.get("label", "Highlight")))

    def _save_clip(self, seconds: int | None) -> None:
        if not trigger_save_clip(trigger="Manual", seconds=seconds):
            self._notify("The replay buffer isn't running. Start it from the sidebar first.", "error", 5000)
            return
        self._notify("Saving your replay…")

    def _take_screenshot(self) -> None:
        self._notify("Capturing screenshot…")
        self._run_task(
            lambda: take_screenshot(self.cfg),
            lambda path: self._notify(f"Screenshot saved · {path.name}", "success"),
            on_error=lambda message: self._notify(f"Screenshot failed: {message[:160]}", "error", 6000),
        )

    def _drop_bookmark(self) -> None:
        def work() -> tuple[int, str]:
            context = detect_active_context(self.cfg)
            return self.db.add_bookmark(context.game_name, "Highlight"), context.game_name

        self._run_task(
            work,
            lambda result: self._notify(f"Bookmark #{result[0]} saved · {result[1]}", "success"),
            on_error=lambda message: self._notify(f"Couldn't save bookmark: {message[:160]}", "error", 6000),
        )

    def _toggle_recording_shortcut(self) -> None:
        if toggle_regular_recording():
            self._notify("Continuous recording toggled", "success")
        else:
            self._notify("Start the replay buffer before toggling recording.", "error", 5000)

    # ------------------------------------------------------------------ games

    def _auto_setup_games(self) -> None:
        """Create or repair supported games' config files (CS2, Dota 2) once at startup."""
        if not self.cfg.get("autoclip", {}).get("auto_install_game_configs", True):
            return
        cfg = self.cfg

        def done(written: list[Any]) -> None:
            if written:
                names = ", ".join(status.name for status, _path in written)
                self._notify(f"Auto-clipping set up for {names}. Restart the game once to apply it.", "success", 7000)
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
            self._notify(f"Couldn't start the replay buffer: {exc}", "error", 6000)
            return
        self._spawn_time = time.monotonic()
        self._starting = True
        self._notify("Starting the replay buffer…")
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
                self._notify("Replay buffer stopped")
            else:
                self._notify("Couldn't stop the replay buffer. Check Diagnostics.", "error", 6000)
            self._tick()

        def failed(message: str) -> None:
            self._daemon_busy = False
            self._notify(f"Couldn't stop the replay buffer: {message[:160]}", "error", 6000)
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
                self._notify("Couldn't stop the replay buffer to apply your settings. Check Diagnostics.", "error", 7000)
            elif result == "stopped":
                self._start_daemon()
            else:
                self._notify("Replay buffer restarted with your new settings", "success")

        def failed(message: str) -> None:
            self._daemon_busy = False
            self._notify(f"Couldn't restart the replay buffer: {message[:160]}", "error", 6000)

        self._run_task(work, done, on_error=failed)

    # ------------------------------------------------------------------ live status

    def _tick(self) -> None:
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
        self._status = status
        self._starting = starting
        self._update_status_widgets()
        self._check_for_new_clips()
        if self.stack.currentIndex() == _PAGE_DIAGNOSTICS:
            self._refresh_diagnostics(rerun=False)

    def _update_status_widgets(self) -> None:
        replay = describe_recorder(self._status, self.cfg, starting=self._starting)
        autoclip = describe_autoclip(self._status, self.cfg)
        hotkeys = describe_hotkeys(self.hotkeys.enabled, self.hotkeys.summary(), self.hotkeys.states)
        self.library_page.set_overview(replay, autoclip, hotkeys)

        headline, detail, kind = replay
        self.side_dot.set_kind(kind)
        self.side_title.setText(headline)
        self.side_detail.setText(detail)
        running = self._status is not None or self._starting
        self.btn_daemon.setText("Stop replay buffer" if running else "Start replay buffer")
        self.btn_daemon.setProperty("primary", "false" if running else "true")
        self.btn_daemon.setProperty("stopping", "true" if running else "false")
        repolish(self.btn_daemon)
        self.btn_daemon.setEnabled(not self._daemon_busy)

        recording = bool(self._status and self._status.get("recorder", {}).get("running"))
        self.overlay_window.set_replay_state(recording, bool(self.cfg["autoclip"]["enabled"]))
        if self.tray is not None:
            self.tray_status.setText(f"Replay buffer: {headline.lower()}")
            self.tray_toggle.setText("Stop replay buffer" if running else "Start replay buffer")
            self.tray_toggle.setEnabled(not self._daemon_busy)
            self.tray.setToolTip(f"Clipz — {headline}")

    def _refresh_diagnostics(self, *, rerun: bool) -> None:
        if rerun:
            self.diagnostics_page.set_busy(True)

            def done(text: str) -> None:
                self._doctor_text = text
                self.diagnostics_page.set_busy(False)
                self._refresh_diagnostics(rerun=False)

            self._run_task(
                lambda: run_doctor(self.cfg),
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

    # ------------------------------------------------------------------ library

    def _on_search(self, text: str) -> None:
        self._search = text
        self._reload_library()

    def _on_filter(self, key: str) -> None:
        self._filter = key
        self._reload_library()

    def _manual_refresh(self) -> None:
        self._fingerprint = self.db.fingerprint()
        self._reload_library()

    def _reload_library(self) -> None:
        games = self.db.list_games()
        total = sum(int(game["count"]) for game in games)
        options = [("all", f"All clips · {total}"), ("fav", "★  Favorites")]
        options += [(f"game:{game['game']}", f"{game['game']} · {game['count']}") for game in games]
        if self._filter not in {key for key, _label in options}:
            self._filter = "all"
        self.library_page.set_filters(options, self._filter)

        game_filter = self._filter[5:] if self._filter.startswith("game:") else None
        clips = self.db.list_clips(
            game=game_filter,
            search=self._search or None,
            favorites_only=self._filter == "fav",
        )
        filtered = bool(self._search) or self._filter != "all"
        self.library_page.set_clips(clips, self.selected_id, filtered=filtered)
        self.library_page.set_storage(self.db.total_storage_bytes(), float(self.cfg["general"]["max_storage_gb"]))
        if self.selected_id is not None:
            current = self.db.get_clip(self.selected_id)
            if current is None:
                self._clip_gone()
            else:
                self.editor_page.load_clip(current)  # same clip: only refreshes the details
        self._refresh_editor_choices()
        if self._fingerprint is None:
            self._fingerprint = self.db.fingerprint()

    def _check_for_new_clips(self) -> None:
        fingerprint = self.db.fingerprint()
        if fingerprint == self._fingerprint:
            return
        previous = self._fingerprint
        self._fingerprint = fingerprint
        self._reload_library()
        if previous is not None and fingerprint[1] > previous[1]:
            newest = self.db.list_clips(limit=1)
            if newest:
                clip = newest[0]
                self._notify(f"Clip saved · {clip['game']} · {clip['trigger_type']}", "success", 4500)

    def _selected(self) -> dict[str, Any] | None:
        return self.db.get_clip(self.selected_id) if self.selected_id is not None else None

    def _escape(self) -> None:
        if self.stack.currentIndex() == _PAGE_EDITOR:
            self._show_page(_PAGE_LIBRARY)

    def _open_clip_id(self, clip_id: int) -> None:
        clip = self.db.get_clip(clip_id)
        if clip:
            self._open_in_editor(clip, autoplay=False)

    def _open_in_editor(self, clip: dict[str, Any], *, autoplay: bool) -> None:
        current = self.db.get_clip(int(clip["id"])) or clip
        self.selected_id = int(current["id"])
        self.library_page.grid.set_selected(self.selected_id)
        self.editor_page.load_clip(current, autoplay=autoplay)
        self._refresh_editor_choices()
        self._show_page(_PAGE_EDITOR)

    def _refresh_editor_choices(self) -> None:
        choices = [
            (int(c["id"]), f"{c['game']} · {c['trigger_type']} · {c['filename']}")
            for c in self.db.list_clips(limit=80)
        ]
        self.editor_page.set_clip_choices(choices, self.selected_id)

    def _clip_gone(self) -> None:
        """The open clip was deleted or removed from the library."""
        self.selected_id = None
        self.editor_page.unload()
        self.library_page.grid.set_selected(None)
        if self.stack.currentIndex() == _PAGE_EDITOR:
            self._show_page(_PAGE_LIBRARY)

    def _clip_context_menu(self, clip: dict[str, Any], position: QtCore.QPoint) -> None:
        menu = QtWidgets.QMenu(self)
        menu.addAction("Open in editor", lambda: self._open_in_editor(clip, autoplay=True))
        favorite = bool(clip.get("favorite"))
        menu.addAction(
            "Remove from favorites" if favorite else "Add to favorites",
            lambda: self._toggle_favorite(clip),
        )
        menu.addAction("Show in folder", lambda: self._show_in_folder(clip))
        menu.addSeparator()
        menu.addAction("Delete…", lambda: self._delete_selected(clip))
        menu.exec(position)

    def _play_external(self) -> None:
        clip = self._selected()
        if not clip:
            return
        path = Path(str(clip["filepath"]))
        if not path.is_file():
            self._notify("That file no longer exists on disk.", "error", 5000)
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
        favorite = not bool(clip.get("favorite"))
        self.db.update_clip(int(clip["id"]), favorite=favorite)
        self._fingerprint = self.db.fingerprint()
        self._reload_library()

    def _save_tags(self, tags: str) -> None:
        clip = self._selected()
        if clip:
            self.db.update_clip(int(clip["id"]), tags=tags)
            self._notify("Tags saved", "success", 2200)

    def _delete_selected(self, clip: dict[str, Any] | None = None) -> None:
        clip = self.db.get_clip(int(clip["id"])) if clip else self._selected()
        if not clip:
            return
        answer = QtWidgets.QMessageBox.question(
            self,
            "Delete clip",
            f"Permanently delete “{clip['filename']}” from disk?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        is_open = self.selected_id is not None and int(clip["id"]) == self.selected_id
        if is_open:
            self.editor_page.release_file()  # the player must let go of the file before it is deleted
        removed = self.db.delete_clip(int(clip["id"]))
        if removed:
            for key in ("filepath", "thumbnail_path"):
                if removed.get(key):
                    try:
                        Path(removed[key]).unlink(missing_ok=True)
                    except OSError as exc:
                        self._notify(f"Removed from the library, but couldn't delete {Path(removed[key]).name}: {exc}", "error", 7000)
        if is_open:
            self._clip_gone()
        self._fingerprint = self.db.fingerprint()
        self._reload_library()
        self._notify("Clip deleted")

    # ------------------------------------------------------------------ clip tools

    def _register_derived(self, out_path: Path, parent: dict[str, Any], trigger: str) -> None:
        if out_path.suffix.lower() not in {".mp4", ".mkv", ".webm"}:
            return
        info = probe_media(out_path)
        thumb = generate_thumbnail(out_path)
        self.db.add_clip(
            filepath=out_path,
            game=str(parent["game"]),
            trigger_type=trigger,
            duration_sec=info.duration_sec,
            size_bytes=info.size_bytes,
            width=info.width,
            height=info.height,
            fps=info.fps,
            audio_tracks=info.audio_tracks,
            thumbnail_path=str(thumb) if thumb else "",
        )

    @staticmethod
    def _derived_path(clip: dict[str, Any], tag: str, extension: str | None = None) -> Path:
        """A new file next to the clip that never overwrites an earlier export."""
        source = Path(str(clip["filepath"]))
        suffix = extension or source.suffix
        candidate = source.with_name(f"{source.stem}_{tag}{suffix}")
        number = 2
        while candidate.exists():
            candidate = source.with_name(f"{source.stem}_{tag}_{number}{suffix}")
            number += 1
        return candidate

    def _run_clip_tool(self, label: str, work: Callable[[dict[str, Any]], Path], trigger: str, done_label: str) -> None:
        clip = self._selected()
        if not clip:
            return
        editor = self.editor_page
        editor.set_busy(True)
        self._notify(label, duration_ms=2500)

        def run() -> Path:
            out = work(clip)
            self._register_derived(out, clip, trigger)
            return out

        def done(out: Path) -> None:
            editor.set_busy(False)
            editor.show_export(str(out))
            self._fingerprint = self.db.fingerprint()
            self._reload_library()
            self._notify(f"{done_label} · {out.name}", "success", 5000)

        def failed(message: str) -> None:
            editor.set_busy(False)
            self._warn("Clipz", message)

        self._run_task(run, done, on_error=failed)

    def _do_trim(self, start: float, end: float, accurate: bool) -> None:
        self._run_clip_tool(
            "Trimming clip…",
            lambda clip: trim_clip(
                Path(clip["filepath"]), start, end, self._derived_path(clip, "trimmed"), accurate=accurate
            ),
            "Trimmed",
            "Trimmed",
        )

    def _do_cut(self, start: float, end: float) -> None:
        self._run_clip_tool(
            "Cutting out the selection…",
            lambda clip: remove_segment(Path(clip["filepath"]), start, end, self._derived_path(clip, "cut")),
            "Edited",
            "Cut saved",
        )

    def _do_compress(self, target_mb: int) -> None:
        self._run_clip_tool(
            f"Compressing to under {target_mb} MB…",
            lambda clip: compress_for_target_size(
                Path(clip["filepath"]), target_mb=float(target_mb), output_path=self._derived_path(clip, f"{target_mb}MB")
            ),
            f"Compressed{target_mb}MB",
            "Compressed",
        )

    def _do_audio(self, mode: str) -> None:
        tags = {"mute-mic": "nomic", "mix": "mixed", "mute-all": "muted", "extract-mp3": "audio"}
        extension = ".mp3" if mode == "extract-mp3" else None
        self._run_clip_tool(
            "Processing audio…",
            lambda clip: process_audio_tracks(
                Path(clip["filepath"]), mode=mode, output_path=self._derived_path(clip, tags.get(mode, "audio"), extension)
            ),
            f"Audio_{sanitize_segment(mode)}",
            "Saved",
        )

    def _do_gif(self, start: float, end: float, fps: int, width: int) -> None:
        stop = min(end, start + 30.0)
        self._run_clip_tool(
            "Exporting GIF…",
            lambda clip: export_gif(
                Path(clip["filepath"]), start, stop, self._derived_path(clip, "clip", ".gif"), fps=fps, width=width
            ),
            "GIF",
            "GIF exported",
        )

    def _do_frame(self, seconds: float) -> None:
        clip = self._selected()
        duration = float(clip.get("duration_sec") or 0.0) if clip else 0.0
        if duration > 0.1:
            seconds = min(seconds, duration - 0.1)  # a frame exactly at the end does not exist
        self._run_clip_tool(
            "Saving the frame…",
            lambda clip: extract_frame(
                Path(clip["filepath"]), seconds, self._derived_path(clip, f"frame_{int(seconds * 1000)}ms", ".png")
            ),
            "Frame",
            "Frame saved",
        )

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
            self._open_in_editor(found, autoplay=False)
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

        try:
            autostart.set_enabled(self.settings_page.login_autostart_enabled())
        except OSError as exc:
            self._notify(f"Couldn't update the login autostart entry: {exc}", "error", 6000)

        self.overlay_window.set_corner(str(updated["overlay"]["corner"]))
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
            self._notify("Settings saved. Restarting the replay buffer to apply them…", "success", 4500)
        else:
            self._notify("Settings saved", "success", 2600)

    # ------------------------------------------------------------------ tray and lifecycle

    def _on_tray_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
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
        self.overlay_window.hide()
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
        for worker in list(self._workers):
            worker.wait(20000)  # never exit with a thread still running
        self.editor_page.shutdown()
        self.settings_page.shutdown()
        self._ui_settings.setValue("geometry", self.saveGeometry())
        QtWidgets.QApplication.quit()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        self._ui_settings.setValue("geometry", self.saveGeometry())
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
                    "Hotkeys and auto-clipping keep working. Quit from the tray menu.",
                    QtWidgets.QSystemTrayIcon.MessageIcon.Information,
                    4000,
                )
            return
        self._quit_app()
        super().closeEvent(event)
