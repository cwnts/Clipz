"""System-wide hotkeys: KDE's KGlobalAccel (direct), with the XDG GlobalShortcuts portal elsewhere.

Qt shortcuts only fire while a Clipz window has focus. Games have focus while you play, so the
hotkeys must be registered with the desktop itself. On KDE Plasma the portal registers actions
but leaves every key unassigned, so Clipz talks to KGlobalAccel directly and assigns the keys.
Other desktops (GNOME, Hyprland, ...) go through the portal, which needs python-dbus + PyGObject.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PyQt6 import QtCore, QtDBus, QtGui

HOTKEY_LABELS: dict[str, str] = {
    "save_clip": "Save replay",
    "save_30s": "Save last 30 seconds",
    "screenshot": "Take screenshot",
    "toggle_recording": "Toggle continuous recording",
    "bookmark": "Drop bookmark",
    "toggle_overlay": "Toggle game bar",
}

_QT = QtCore.Qt
_MODIFIER_MASK = (
    _QT.KeyboardModifier.ControlModifier.value
    | _QT.KeyboardModifier.AltModifier.value
    | _QT.KeyboardModifier.MetaModifier.value
)
_KEY_F1 = _QT.Key.Key_F1.value
_KEY_F35 = _QT.Key.Key_F35.value
_KEY_BACK = _QT.Key.Key_Back.value
_STANDALONE_KEYS = {
    _QT.Key.Key_Print.value,
    _QT.Key.Key_Pause.value,
    _QT.Key.Key_ScrollLock.value,
    _QT.Key.Key_SysReq.value,
}


@dataclass(frozen=True)
class HotkeyState:
    """What happened to one hotkey: active | pending | inapp | conflict | error | off."""

    status: str
    detail: str = ""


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


def _single_combination(sequence: str) -> QtCore.QKeyCombination | None:
    parsed = QtGui.QKeySequence(sequence, QtGui.QKeySequence.SequenceFormat.PortableText)
    return parsed[0] if parsed.count() == 1 else None


def _is_standalone_key(key: int) -> bool:
    return _KEY_F1 <= key <= _KEY_F35 or key in _STANDALONE_KEYS or _KEY_BACK <= key <= 0x010000FF


def global_shortcut_problem(sequence: str) -> str | None:
    """Why `sequence` cannot safely be a system-wide hotkey, or None if it can (or is empty)."""
    sequence = sequence.strip()
    if not sequence:
        return None
    combo = _single_combination(sequence)
    if combo is None:
        return "Multi-step shortcuts can't be system-wide"
    if combo.keyboardModifiers().value & _MODIFIER_MASK:
        return None
    if _is_standalone_key(combo.key().value):
        return None
    return "Add Ctrl, Alt or Meta (or use an F-key) to make it system-wide. Bare keys would break typing everywhere"


def global_shortcut_warning(sequence: str) -> str | None:
    """A softer heads-up: the hotkey is allowed but shadows a shortcut other apps commonly use."""
    combo = _single_combination(sequence.strip()) if sequence.strip() else None
    if combo is None or global_shortcut_problem(sequence) is not None:
        return None
    mods = combo.keyboardModifiers().value
    key = combo.key().value
    if mods & (_QT.KeyboardModifier.AltModifier.value | _QT.KeyboardModifier.MetaModifier.value):
        return None
    if mods & _QT.KeyboardModifier.ControlModifier.value and not _is_standalone_key(key):
        return f"{sequence} will also stop working in other apps while Clipz runs. Alt or Meta avoids that"
    return None


# --------------------------------------------------------------------------------------------------
# KDE Plasma: KGlobalAccel over QtDBus
# --------------------------------------------------------------------------------------------------

_KDE_SERVICE = "org.kde.kglobalaccel"
_KDE_PATH = "/kglobalaccel"
_KDE_IFACE = "org.kde.KGlobalAccel"
_KDE_COMPONENT_IFACE = "org.kde.kglobalaccel.Component"
_SET_PRESENT = 2
_NO_AUTOLOADING = 4
_ASSIGN_FLAGS = _SET_PRESENT | _NO_AUTOLOADING


class HotkeyError(RuntimeError):
    """A desktop hotkey service call failed."""


def _typed_array(element: QtCore.QMetaType.Type, values: list[Any]) -> QtDBus.QDBusArgument:
    arg = QtDBus.QDBusArgument()
    arg.beginArray(element.value)
    for value in values:
        arg.add(value, element.value)
    arg.endArray()
    return arg


def _uint(value: int) -> QtDBus.QDBusArgument:
    arg = QtDBus.QDBusArgument()
    arg.add(value, QtCore.QMetaType.Type.UInt.value)
    return arg


class KGlobalAccelBackend(QtCore.QObject):
    """Registers and assigns global shortcuts straight through KDE's kglobalacceld."""

    activated = QtCore.pyqtSignal(str)

    def __init__(self, component: str = "clipz", friendly: str = "Clipz", parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.component = component
        self.friendly = friendly
        self._connected_path = ""
        self._registered: list[str] = []

    @staticmethod
    def available() -> bool:
        bus = QtDBus.QDBusConnection.sessionBus()
        return bool(bus.isConnected() and bus.interface().isServiceRegistered(_KDE_SERVICE).value())

    def _call(self, method: str, *args: Any, path: str = _KDE_PATH, iface: str = _KDE_IFACE) -> list[Any]:
        message = QtDBus.QDBusMessage.createMethodCall(_KDE_SERVICE, path, iface, method)
        message.setArguments(list(args))
        reply = QtDBus.QDBusConnection.sessionBus().call(message, QtDBus.QDBus.CallMode.Block, 3000)
        if reply.type() == QtDBus.QDBusMessage.MessageType.ErrorMessage:
            raise HotkeyError(reply.errorMessage() or reply.errorName())
        return list(reply.arguments())

    def _action_id(self, action: str, label: str) -> QtDBus.QDBusArgument:
        return _typed_array(QtCore.QMetaType.Type.QString, [self.component, action, self.friendly, label])

    def _component_path(self) -> str | None:
        try:
            return str(self._call("getComponent", self.component)[0])
        except HotkeyError:
            return None

    def _component_actions(self) -> list[tuple[str, list[int], list[int]]]:
        """(action id, active keys, default keys) for everything currently registered under our component."""
        path = self._component_path()
        if path is None:
            return []
        rows = self._call("allShortcutInfos", path=path, iface=_KDE_COMPONENT_IFACE)
        entries = rows[0] if rows else []
        return [
            (str(entry[0]), list(entry[6]), list(entry[7]))
            for entry in entries
            if isinstance(entry, (tuple, list)) and len(entry) >= 8
        ]

    def _purge_unsafe_defaults(self) -> None:
        """Drop registrations whose KDE 'reset to default' key would hijack a bare key system-wide."""
        for action, _keys, defaults in self._component_actions():
            for key in defaults:
                text = QtGui.QKeySequence(key).toString(QtGui.QKeySequence.SequenceFormat.PortableText)
                if global_shortcut_problem(text) is not None:
                    self._call("unregister", self.component, action)
                    break

    def _owner_of(self, key: int, action: str) -> str | None:
        rows = self._call("getGlobalShortcutsByKey", key)
        for entry in rows[0] if rows else []:
            if not isinstance(entry, (tuple, list)) or len(entry) < 4:
                continue
            if (str(entry[2]), str(entry[0])) != (self.component, action):
                return f"{entry[1]} ({entry[3]})"
        return None

    def _ensure_connected(self) -> None:
        path = self._component_path()
        if path is None or path == self._connected_path:
            return
        bus = QtDBus.QDBusConnection.sessionBus()
        if not bus.connect(_KDE_SERVICE, path, _KDE_COMPONENT_IFACE, "globalShortcutPressed", self._on_pressed):
            raise HotkeyError("Unable to listen for KDE global shortcut activations")
        self._connected_path = path

    @QtCore.pyqtSlot(str, str, "qlonglong")
    def _on_pressed(self, component: str, action: str, _timestamp: int) -> None:
        if component == self.component:
            self.activated.emit(action)

    def apply(self, actions: dict[str, tuple[str, str]]) -> dict[str, HotkeyState]:
        """Assign each (label, sequence) in `actions`; an empty sequence releases that action's key."""
        results: dict[str, HotkeyState] = {}
        try:
            self._purge_unsafe_defaults()
        except HotkeyError:
            pass
        for action, (label, sequence) in actions.items():
            try:
                aid = self._action_id(action, label)
                self._call("doRegister", aid)
                if action not in self._registered:
                    self._registered.append(action)
                combo = _single_combination(sequence) if sequence else None
                if not sequence or combo is None:
                    self._call("setShortcut", aid, _typed_array(QtCore.QMetaType.Type.Int, []), _uint(_ASSIGN_FLAGS))
                    results[action] = HotkeyState("off")
                    continue
                key = combo.toCombined()
                owner = self._owner_of(key, action)
                if owner:
                    self._call("setShortcut", aid, _typed_array(QtCore.QMetaType.Type.Int, []), _uint(_ASSIGN_FLAGS))
                    results[action] = HotkeyState("conflict", f"{sequence} is already used by {owner}")
                    continue
                assigned = self._call(
                    "setShortcut", aid, _typed_array(QtCore.QMetaType.Type.Int, [key]), _uint(_ASSIGN_FLAGS)
                )
                if assigned and key in assigned[0]:
                    results[action] = HotkeyState("active", f"{sequence} is registered with KDE")
                else:
                    results[action] = HotkeyState("error", f"KDE did not accept {sequence}")
            except HotkeyError as exc:
                results[action] = HotkeyState("error", str(exc))
        try:
            self._ensure_connected()
        except HotkeyError as exc:
            for action, state in results.items():
                if state.status == "active":
                    results[action] = HotkeyState("error", str(exc))
        return results

    def release(self, *, remove: bool) -> None:
        """Stop grabbing our keys. `remove` also deletes the registrations from KDE's shortcut settings."""
        try:
            for action, _keys, _defaults in self._component_actions():
                if remove:
                    self._call("unregister", self.component, action)
                else:
                    self._call("setInactive", self._action_id(action, HOTKEY_LABELS.get(action, action)))
        except HotkeyError:
            pass


# --------------------------------------------------------------------------------------------------
# Everything else: XDG desktop portal (python-dbus + GLib on a worker thread)
# --------------------------------------------------------------------------------------------------

_PORTAL_SERVICE = "org.freedesktop.portal.Desktop"
_PORTAL_PATH = "/org/freedesktop/portal/desktop"
_PORTAL_INTERFACE = "org.freedesktop.portal.GlobalShortcuts"
_REQUEST_INTERFACE = "org.freedesktop.portal.Request"
_SESSION_INTERFACE = "org.freedesktop.portal.Session"


class GlobalShortcutsPortal(QtCore.QObject):
    """Registers global shortcuts with the desktop portal, including while games are focused."""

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
                "System-wide hotkeys on this desktop need the optional python-dbus and python-gobject packages."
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


# --------------------------------------------------------------------------------------------------
# Facade used by the desktop app
# --------------------------------------------------------------------------------------------------


class GlobalHotkeys(QtCore.QObject):
    """Picks the right backend, applies the configured hotkeys, and reports per-hotkey state."""

    activated = QtCore.pyqtSignal(str)
    changed = QtCore.pyqtSignal()

    def __init__(self, parent: QtCore.QObject | None = None, component: str = "clipz") -> None:
        super().__init__(parent)
        self._component = component
        self._kde: KGlobalAccelBackend | None = None
        self._portal: GlobalShortcutsPortal | None = None
        self.backend = ""
        self.enabled = False
        self.error = ""
        self._kde_retries = 0
        self._latest: tuple[bool, dict[str, str]] = (False, {})
        self._retry_timer = QtCore.QTimer(self)  # owned, so it can never fire after this object is gone
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(lambda: self.apply(*self._latest))
        self.states: dict[str, HotkeyState] = {}

    def summary(self) -> str:
        if not self.enabled:
            return "System-wide hotkeys are off"
        if self.error:
            return self.error
        active = sum(1 for state in self.states.values() if state.status in {"active", "pending"})
        return f"{active} system-wide hotkey{'s' if active != 1 else ''} via {self.backend}"

    def apply(self, enabled: bool, sequences: dict[str, str]) -> None:
        self.enabled = enabled
        self.error = ""
        self.states = {}
        self._latest = (enabled, dict(sequences))
        self._retry_timer.stop()
        bindable: dict[str, str] = {}
        for action in HOTKEY_LABELS:
            sequence = str(sequences.get(action, "")).strip()
            problem = global_shortcut_problem(sequence)
            if not sequence:
                self.states[action] = HotkeyState("off", "No shortcut set")
            elif problem:
                self.states[action] = HotkeyState("inapp", problem)
            else:
                bindable[action] = sequence

        if not enabled:
            self._release(remove=True)
            for action in HOTKEY_LABELS:
                self.states[action] = HotkeyState("off")
            self.changed.emit()
            return

        if KGlobalAccelBackend.available():
            self.backend = "KDE Plasma"
            self._apply_kde(bindable)
        elif self._expects_kde() and self._kde_retries < 5:
            # Started at login before KDE's shortcut service was up; try again shortly.
            self._kde_retries += 1
            self.backend = "KDE Plasma"
            self.error = "Waiting for KDE's shortcut service…"
            self._retry_timer.start(3000)
        else:
            self._apply_portal(bindable)
        self.changed.emit()

    @staticmethod
    def _expects_kde() -> bool:
        return "kde" in (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()

    def shutdown(self) -> None:
        self._retry_timer.stop()
        self._release(remove=False)
        if self._portal is not None:
            self._portal.shutdown()

    def _release(self, *, remove: bool) -> None:
        if self._kde is not None:
            self._kde.release(remove=remove)
        elif remove and KGlobalAccelBackend.available():
            # A previous run (or the portal) may have left registrations behind.
            KGlobalAccelBackend(self._component, "Clipz", self).release(remove=True)
        if self._portal is not None and remove:
            self._portal.close_session()

    def _apply_kde(self, bindable: dict[str, str]) -> None:
        if self._kde is None:
            self._kde = KGlobalAccelBackend(self._component, "Clipz", self)
            self._kde.activated.connect(self.activated)
        request = {action: (label, bindable.get(action, "")) for action, label in HOTKEY_LABELS.items()}
        for action, state in self._kde.apply(request).items():
            if state.status == "off" and self.states.get(action, HotkeyState("off")).status in {"inapp", "off"}:
                continue  # keep the explanation for why a key stays in-app only or unset
            self.states[action] = state

    def _apply_portal(self, bindable: dict[str, str]) -> None:
        self.backend = "the desktop portal"
        if not bindable:
            if self._portal is not None:
                self._portal.close_session()
            return
        try:
            if self._portal is None:
                self._portal = GlobalShortcutsPortal(self)
                self._portal.activated.connect(self.activated)
                self._portal.registered.connect(self._portal_registered)
                self._portal.failed.connect(self._portal_failed)
            self._portal.register(
                {
                    action: {
                        "description": HOTKEY_LABELS[action],
                        "preferred_trigger": portal_trigger(sequence),
                    }
                    for action, sequence in bindable.items()
                }
            )
        except (RuntimeError, TypeError, ValueError) as exc:
            self.error = str(exc)
            for action in bindable:
                self.states[action] = HotkeyState("error", str(exc))
            return
        for action in bindable:
            self.states[action] = HotkeyState("pending", "Waiting for your desktop to confirm")

    def _portal_registered(self) -> None:
        for action, state in list(self.states.items()):
            if state.status == "pending":
                self.states[action] = HotkeyState("active", "Registered. Your desktop may ask you to confirm the keys")
        self.changed.emit()

    def _portal_failed(self, message: str) -> None:
        self.error = message
        for action, state in list(self.states.items()):
            if state.status == "pending":
                self.states[action] = HotkeyState("error", message)
        self.changed.emit()
