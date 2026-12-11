"""System-wide game shortcuts through the XDG desktop portal."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from typing import Any

from PyQt6 import QtCore


_PORTAL_SERVICE = "org.freedesktop.portal.Desktop"
_PORTAL_PATH = "/org/freedesktop/portal/desktop"
_PORTAL_INTERFACE = "org.freedesktop.portal.GlobalShortcuts"
_REQUEST_INTERFACE = "org.freedesktop.portal.Request"
_SESSION_INTERFACE = "org.freedesktop.portal.Session"


def portal_trigger(sequence: str) -> str:
    """Convert a Qt portable key sequence to the XDG shortcut trigger format."""
    aliases = {
        "Alt": "ALT",
        "Ctrl": "CTRL",
        "Shift": "SHIFT",
        "Meta": "META",
        "Return": "ENTER",
        "Escape": "ESC",
        "Space": "SPACE",
        "PageUp": "PAGEUP",
        "PageDown": "PAGEDOWN",
    }
    return "+".join(aliases.get(part, part.upper()) for part in sequence.split("+") if part)


class GlobalShortcutsPortal(QtCore.QObject):
    """Registers global shortcuts with the desktop, including while games are focused."""

    activated = QtCore.pyqtSignal(str)
    registered = QtCore.pyqtSignal()
    failed = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._dbus: Any = None
        self._glib: Any = None
        self._bus: Any = None
        self._portal: Any = None
        self._loop: Any = None
        self._thread: threading.Thread | None = None
        self._session_handle = ""
        self._pending_requests: dict[str, Callable[[int, dict[str, Any]], None]] = {}
        self._shortcuts: dict[str, dict[str, str]] = {}
        self._generation = 0

    def register(self, shortcuts: dict[str, dict[str, str]]) -> None:
        if not shortcuts:
            raise ValueError("At least one global shortcut must be configured.")
        self._ensure_bus()
        self._shortcuts = shortcuts
        self._generation += 1
        generation = self._generation
        token = f"clipz_{uuid.uuid4().hex}"
        self._glib.idle_add(self._close_session_in_loop)
        self._glib.idle_add(self._create_session, token, generation)

    def close_session(self) -> None:
        self._generation += 1
        if self._glib is not None and self._loop is not None:
            self._glib.idle_add(self._close_session_in_loop)

    def shutdown(self) -> None:
        self.close_session()
        if self._glib is None or self._loop is None:
            return
        self._glib.idle_add(self._stop_loop)
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _ensure_bus(self) -> None:
        if self._thread is not None:
            return
        try:
            import dbus
            from dbus.mainloop.glib import DBusGMainLoop, threads_init
            from gi.repository import GLib
        except ImportError as exc:
            raise RuntimeError(
                "Global hotkeys require the optional python-dbus and PyGObject packages."
            ) from exc

        threads_init()
        DBusGMainLoop(set_as_default=True)
        try:
            bus = dbus.SessionBus()
            portal = dbus.Interface(
                bus.get_object(_PORTAL_SERVICE, _PORTAL_PATH),
                _PORTAL_INTERFACE,
            )
        except dbus.DBusException as exc:
            raise RuntimeError(f"The session D-Bus or GlobalShortcuts portal is unavailable: {exc}") from exc

        self._dbus = dbus
        self._glib = GLib
        self._bus = bus
        self._portal = portal
        self._loop = GLib.MainLoop()
        bus.add_signal_receiver(
            self._on_portal_response,
            signal_name="Response",
            dbus_interface=_REQUEST_INTERFACE,
            path_keyword="path",
        )
        bus.add_signal_receiver(
            self._on_activated,
            signal_name="Activated",
            dbus_interface=_PORTAL_INTERFACE,
            path=_PORTAL_PATH,
        )
        self._thread = threading.Thread(target=self._loop.run, name="clipz-global-shortcuts", daemon=True)
        self._thread.start()

    def _create_session(self, token: str, generation: int) -> bool:
        if generation != self._generation:
            return False
        options = self._dbus.Dictionary(
            {
                "handle_token": f"{token}_request",
                "session_handle_token": f"{token}_session",
            },
            signature="sv",
        )
        try:
            request_path = str(self._portal.CreateSession(options))
        except (self._dbus.DBusException, TypeError, ValueError) as exc:
            self.failed.emit(f"Unable to create the global-shortcut session: {exc}")
            return False
        self._pending_requests[request_path] = (
            lambda response, results: self._on_session_created(response, results, generation)
        )
        return False

    def _on_portal_response(
        self,
        response: int,
        results: dict[str, Any],
        path: str | None = None,
    ) -> None:
        if path is None:
            return
        callback = self._pending_requests.pop(str(path), None)
        if callback is not None:
            callback(int(response), results)

    def _on_session_created(
        self,
        response: int,
        results: dict[str, Any],
        generation: int,
    ) -> None:
        if generation != self._generation:
            stale_handle = results.get("session_handle")
            if stale_handle:
                self._close_portal_session(str(stale_handle))
            return
        if response != 0:
            self.failed.emit("The desktop declined the Clipz global-shortcut session.")
            return
        session_handle = results.get("session_handle")
        if not session_handle:
            self.failed.emit("The desktop portal created no global-shortcut session handle.")
            return
        self._session_handle = str(session_handle)

        shortcuts = self._dbus.Array(
            [
                self._dbus.Struct(
                    (
                        shortcut_id,
                        self._dbus.Dictionary(
                            {
                                "description": details["description"],
                                "preferred_trigger": details["preferred_trigger"],
                            },
                            signature="sv",
                        ),
                    ),
                    signature="sa{sv}",
                )
                for shortcut_id, details in self._shortcuts.items()
            ],
            signature="(sa{sv})",
        )
        options = self._dbus.Dictionary(
            {"handle_token": f"clipz_{uuid.uuid4().hex}_bind"},
            signature="sv",
        )
        try:
            request_path = str(
                self._portal.BindShortcuts(
                    self._dbus.ObjectPath(self._session_handle),
                    shortcuts,
                    "",
                    options,
                )
            )
        except (self._dbus.DBusException, TypeError, ValueError) as exc:
            self.failed.emit(f"Unable to register global game shortcuts: {exc}")
            return
        self._pending_requests[request_path] = (
            lambda bind_response, _bind_results: self._on_shortcuts_bound(
                bind_response,
                generation,
            )
        )

    def _on_shortcuts_bound(self, response: int, generation: int) -> None:
        if generation != self._generation:
            return
        if response == 0:
            self.registered.emit()
        elif response == 1:
            self.failed.emit("Global game shortcuts were not approved.")
        else:
            self.failed.emit(f"Global game shortcut registration failed (portal response {response}).")

    def _on_activated(
        self,
        session_handle: Any,
        shortcut_id: str,
        _timestamp: int,
        _options: dict[str, Any],
    ) -> None:
        if str(session_handle) == self._session_handle:
            self.activated.emit(shortcut_id)

    def _close_session_in_loop(self) -> bool:
        session_handle = self._session_handle
        self._session_handle = ""
        if not session_handle:
            return False
        self._close_portal_session(session_handle)
        return False

    def _close_portal_session(self, session_handle: str) -> None:
        try:
            session = self._dbus.Interface(
                self._bus.get_object(_PORTAL_SERVICE, session_handle),
                _SESSION_INTERFACE,
            )
            session.Close()
        except self._dbus.DBusException as exc:
            self.failed.emit(f"Unable to close the global-shortcut session: {exc}")

    def _stop_loop(self) -> bool:
        self._close_session_in_loop()
        self._loop.quit()
        return False
