"""Native Qt6 desktop application for Clipz."""

from __future__ import annotations

import argparse
import faulthandler
import getpass
import os
import re
import signal
import socket
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

from . import sysinfo
from .theme import CLIPZ_ICON_SVG, PALETTE, build_stylesheet


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="clipz-app", add_help=True)
    parser.add_argument("--background", "--minimized", action="store_true", help="Start hidden in the system tray")
    parser.add_argument("--smoke-test", metavar="FOLDER", help=argparse.SUPPRESS)  # release builds check themselves
    args, _unknown = parser.parse_known_args(argv)
    return args


def _quit_on_signals(app: Any, quit_app: Callable[[], Any]) -> None:
    """Ctrl+C, `kill` and logging out quit cleanly.

    Python runs its signal handlers only between two lines of Python, and Qt's event loop has none while it waits. So
    the signal also writes to a socket that Qt watches, which wakes the loop up without any polling.
    """
    from PyQt6 import QtCore

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_args: quit_app())
    if sysinfo.IS_WINDOWS:  # Qt can't watch this socket there
        ticker = QtCore.QTimer(app)
        ticker.timeout.connect(lambda: None)
        ticker.start(2000)
        return
    reader, writer = socket.socketpair()
    reader.setblocking(False)
    writer.setblocking(False)
    signal.set_wakeup_fd(writer.fileno(), warn_on_full_buffer=False)

    def drain() -> None:
        try:
            reader.recv(4096)
        except BlockingIOError:
            pass

    watcher = QtCore.QSocketNotifier(reader.fileno(), QtCore.QSocketNotifier.Type.Read, app)
    watcher.activated.connect(drain)
    app.signal_sockets = (reader, writer)  # closed sockets would end the watching


def launch_desktop_app(argv: list[str] | None = None) -> int:
    """Launch the Clipz desktop application with system-tray integration."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    sysinfo.setup_logging()
    sysinfo.setup_console()
    sysinfo.setup_bundled_tools()
    try:
        from PyQt6 import QtCore, QtGui, QtNetwork, QtWidgets

        from . import catalog
        from .ui import fonts
        from .ui.assets import ensure_assets
        from .ui.window import ClipzWindow
    except ImportError as exc:
        raise RuntimeError(
            f"The Clipz desktop app needs PyQt6 with SVG support ({exc}).\n"
            "Install on CachyOS with: sudo pacman -S python-pyqt6 qt6-svg"
        ) from exc

    app = QtWidgets.QApplication(sys.argv[:1])
    if sysinfo.is_frozen():  # Qt has read these by now; programs we start, like a file manager, need their own Qt
        for name in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
            os.environ.pop(name, None)
    app.setApplicationName("Clipz")
    app.setApplicationDisplayName("Clipz")
    app.setDesktopFileName("clipz")
    app.setStyle("Fusion")
    fonts.load_fonts()
    short_time = QtCore.QLocale.system().timeFormat(QtCore.QLocale.FormatType.ShortFormat)
    catalog.use_24_hour_clock = "a" not in short_time.lower()
    _apply_palette(app, QtGui)
    app.setStyleSheet(build_stylesheet(ensure_assets()))
    icon = _build_app_icon(QtGui, QtCore)
    app.setWindowIcon(icon)
    app.setQuitOnLastWindowClosed(False)

    if args.smoke_test:
        faulthandler.dump_traceback_later(120, exit=True)  # a frozen window says where it hangs, and ends
        return _smoke_test(app, ClipzWindow(icon), Path(args.smoke_test))

    # One window per user: a second launch just brings the running one forward.
    server_name = f"clipz-gui-{re.sub(r'[^A-Za-z0-9_.-]', '_', getpass.getuser())}"
    if _ask_running_instance_to_show(QtNetwork, server_name):
        return 0
    server = QtNetwork.QLocalServer()
    if not server.listen(server_name):
        # Either a launch racing ours won the socket, or a crashed run left a stale one behind.
        if _ask_running_instance_to_show(QtNetwork, server_name):
            return 0
        QtNetwork.QLocalServer.removeServer(server_name)
        server.listen(server_name)

    window = ClipzWindow(icon)

    def _excepthook(exc_type, exc, tb):  # type: ignore[no-untyped-def]
        # PyQt6 aborts the process on an uncaught exception in a slot; that would strand the global hotkeys.
        traceback.print_exception(exc_type, exc, tb)
        try:
            window._notify(f"Unexpected error: {exc}", "error", 8000)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = _excepthook

    def _on_connection() -> None:
        connection = server.nextPendingConnection()
        if connection is not None:
            connection.disconnectFromServer()
        window.show_window()

    server.newConnection.connect(_on_connection)

    start_hidden = (args.background or window.cfg["general"].get("start_minimized", False)) and window.tray is not None
    if not start_hidden:
        window.show()

    _quit_on_signals(app, window.request_quit)
    app.aboutToQuit.connect(window.hotkeys.shutdown)
    return app.exec()


def _smoke_test(app: Any, window: Any, folder: Path) -> int:
    """Open every page of the real window, play a clip, save a picture of each to `folder`, and quit.

    Returns 1 when something raised or didn't play. Finished builds check themselves with it, see packaging/smoke_test.py.
    """
    from PyQt6 import QtCore

    problems: list[str] = []

    def failed(exc_type: Any, exc: BaseException, tb: Any) -> None:
        traceback.print_exception(exc_type, exc, tb)
        problems.append(repr(exc))

    def photograph(picture: Any, name: str, *, required: bool = True) -> None:
        if picture.width() > 1200:
            picture = picture.scaledToWidth(1200, QtCore.Qt.TransformationMode.SmoothTransformation)
        if not picture.save(str(folder / f"{name}.jpg"), "JPG", 72) and required:
            problems.append(f"could not save {name}.jpg")

    def playing() -> bool:
        return window.editor_page.is_playing() and window.editor_page.position_seconds() > 1.0

    sys.excepthook = failed
    folder.mkdir(parents=True, exist_ok=True)
    window.cfg["general"]["autostart_replay"] = False  # look around, don't record
    clips = sorted(window.db.list_clips(limit=20), key=lambda clip: -float(clip["duration_sec"] or 0))
    # (name, how to get there, what to wait for)
    scenes: list[tuple[str, Callable[[], Any], Callable[[], bool] | None]] = [
        ("home", lambda: window._go("home"), None),
        ("clips", lambda: window._go("clips"), None),
    ]
    if clips:
        scenes += [
            ("game", lambda: window._go(f"game:{clips[0]['game']}"), None),
            ("player", lambda: window._open_in_editor(clips[0], autoplay=True), playing),
        ]
    scenes += [
        ("settings", lambda: window._show_page(2), None),
        ("diagnostics", lambda: window._show_page(3), None),
    ]
    total, was_in_front = len(scenes), False

    def next_scene() -> None:
        if not scenes:
            window._force_quit = True
            window.close()
            app.exit(1 if problems else 0)
            return
        name, go, ready = scenes.pop(0)

        def look(tries: int = 40) -> None:
            nonlocal was_in_front
            was_in_front |= window.isActiveWindow()
            if ready is not None and not ready() and tries:
                QtCore.QTimer.singleShot(250, lambda: look(tries - 1))
                return
            try:
                if ready is not None and not ready():
                    problems.append(f"{name} was not ready after 12 seconds")
                photograph(window.grab(), name)
                if name == "player" and app.platformName() != "offscreen":
                    # The video has a surface of its own that window.grab() can't see. Some systems refuse this one.
                    photograph(app.primaryScreen().grabWindow(0), "screen", required=False)
            finally:
                next_scene()

        try:
            go()
        finally:
            QtCore.QTimer.singleShot(2500, look)

    room = app.primaryScreen().availableGeometry()
    window.resize(min(1280, room.width() - 20), min(800, room.height() - 60))  # with room for the title bar
    window.move(room.topLeft())
    window.show()
    QtCore.QTimer.singleShot(1500, next_scene)
    QtCore.QTimer.singleShot(90_000, lambda: app.exit(2))
    code = app.exec()
    window.hotkeys.shutdown()
    where = f"platform {app.platformName()}, {'in front' if was_in_front else 'never in front'}"
    print(f"smoke test: {total} pages, {len(problems)} problems, {where}", *problems, sep="\n")
    return code


def _ask_running_instance_to_show(QtNetwork, server_name: str) -> bool:  # type: ignore[no-untyped-def]
    probe = QtNetwork.QLocalSocket()
    probe.connectToServer(server_name)
    if not probe.waitForConnected(400):
        return False
    probe.write(b"show\n")
    probe.flush()
    probe.waitForBytesWritten(400)
    probe.disconnectFromServer()
    return True


def _build_app_icon(QtGui, QtCore):  # type: ignore[no-untyped-def]
    """The icon this version was made with. An installed file may belong to an older Clipz, so it is the last resort."""
    icon = QtGui.QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        data = QtCore.QBuffer()
        data.setData(CLIPZ_ICON_SVG.encode("utf-8"))
        reader = QtGui.QImageReader(data, b"svg")
        reader.setScaledSize(QtCore.QSize(size, size))
        image = reader.read()
        if not image.isNull():
            icon.addPixmap(QtGui.QPixmap.fromImage(image))
    return icon if not icon.isNull() else QtGui.QIcon.fromTheme("clipz")  # no SVG support in this Qt


def _apply_palette(app, QtGui) -> None:  # type: ignore[no-untyped-def]
    """Dark palette for everything the stylesheet does not paint (native dialogs, message boxes)."""
    palette = QtGui.QPalette()
    roles = QtGui.QPalette.ColorRole
    mapping = {
        roles.Window: PALETTE["bg_base"],
        roles.WindowText: PALETTE["text_primary"],
        roles.Base: PALETTE["bg_elevated"],
        roles.AlternateBase: PALETTE["bg_surface"],
        roles.Text: PALETTE["text_primary"],
        roles.Button: PALETTE["bg_elevated"],
        roles.ButtonText: PALETTE["text_primary"],
        roles.ToolTipBase: PALETTE["bg_elevated"],
        roles.ToolTipText: PALETTE["text_primary"],
        roles.Highlight: PALETTE["accent_pressed"],
        roles.HighlightedText: "#ffffff",
        roles.PlaceholderText: PALETTE["text_muted"],
        roles.Link: PALETTE["accent_hover"],
    }
    for role, color in mapping.items():
        palette.setColor(role, QtGui.QColor(color))
    app.setPalette(palette)
