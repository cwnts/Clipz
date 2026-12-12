"""Native Qt6 desktop application for Clipz (Black & Dark Red)."""

from __future__ import annotations

import argparse
import getpass
import re
import signal
import sys
import traceback
from pathlib import Path

from . import sysinfo
from .theme import CLIPZ_ICON_SVG, PALETTE, build_stylesheet


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="clipz-app", add_help=True)
    parser.add_argument("--background", "--minimized", action="store_true", help="Start hidden in the system tray")
    args, _unknown = parser.parse_known_args(argv)
    return args


def launch_desktop_app(argv: list[str] | None = None) -> int:
    """Launch the Clipz desktop application with system-tray integration."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    sysinfo.setup_logging()
    sysinfo.setup_console()
    sysinfo.setup_bundled_tools()
    try:
        from PyQt6 import QtCore, QtGui, QtNetwork, QtWidgets

        from .ui.assets import ensure_assets
        from .ui.window import ClipzWindow
    except ImportError as exc:
        raise RuntimeError(
            f"The Clipz desktop app needs PyQt6 with SVG support ({exc}).\n"
            "Install on CachyOS with: sudo pacman -S python-pyqt6 qt6-svg"
        ) from exc

    app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName("Clipz")
    app.setApplicationDisplayName("Clipz")
    app.setDesktopFileName("clipz")
    app.setStyle("Fusion")
    _apply_palette(app, QtGui)
    app.setStyleSheet(build_stylesheet(ensure_assets()))
    icon = _build_app_icon(QtGui)
    app.setWindowIcon(icon)
    app.setQuitOnLastWindowClosed(False)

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

    # Ctrl+C / `kill` / logout quit cleanly (Python only sees signals while the event loop ticks).
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_a: window.request_quit())
    ticker = QtCore.QTimer()
    ticker.start(500)
    ticker.timeout.connect(lambda: None)
    app.aboutToQuit.connect(window.hotkeys.shutdown)
    return app.exec()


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


def _build_app_icon(QtGui):  # type: ignore[no-untyped-def]
    for candidate in (
        Path("/usr/share/icons/hicolor/scalable/apps/clipz.svg"),
        Path.home() / ".local/share/icons/hicolor/scalable/apps/clipz.svg",
        Path(__file__).resolve().parent.parent / "share" / "clipz.svg",
        sysinfo.resource_dir() / "share" / "clipz.svg",
        sysinfo.install_dir() / "share" / "clipz.svg",
    ):
        if candidate.is_file():
            icon = QtGui.QIcon(str(candidate))
            if not icon.isNull():
                return icon
    pixmap = QtGui.QPixmap()
    pixmap.loadFromData(CLIPZ_ICON_SVG.encode("utf-8"), "SVG")
    return QtGui.QIcon(pixmap)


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
