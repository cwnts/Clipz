"""System-wide hotkeys: Windows RegisterHotKey, macOS RegisterEventHotKey, KDE's KGlobalAccel or the XDG portal.

Qt shortcuts only fire while a Clipz window has focus. Games have focus while you play, so the
hotkeys must be registered with the desktop itself. On KDE Plasma the portal registers actions
but leaves every key unassigned, so Clipz talks to KGlobalAccel directly and assigns the keys.
Other desktops (GNOME, Hyprland, COSMIC, Sway, ...) go through the XDG portal over Clipz's own
pure-Python DBus wire client (clipz.dbus_wire) — zero python-dbus or PyGObject packages needed,
including inside the Linux AppImage.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PyQt6 import QtCore, QtGui

from . import sysinfo

try:  # QtDBus does not exist in the Windows PyQt6 wheels
    from PyQt6 import QtDBus
except ImportError:  # pragma: no cover - depends on the platform
    QtDBus = None  # type: ignore[assignment]

HOTKEY_LABELS: dict[str, str] = {
    "save_clip": "Save clip",
    "save_30s": "Save the last 30 seconds",
    "screenshot": "Take a screenshot",
    "toggle_recording": "Start or stop recording",
    "bookmark": "Add a bookmark",
    "toggle_overlay": "Open the overlay",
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


def _shown(sequence: str) -> str:
    """The shortcut the way this system writes it: ⌃⌥S on a Mac, Ctrl+Alt+S elsewhere."""
    if not sysinfo.IS_MACOS:
        return sequence
    portable, native = QtGui.QKeySequence.SequenceFormat.PortableText, QtGui.QKeySequence.SequenceFormat.NativeText
    return QtGui.QKeySequence(sequence, portable).toString(native)


def global_shortcut_problem(sequence: str) -> str | None:
    """Why `sequence` cannot safely be a system-wide hotkey, or None if it can (or is empty)."""
    sequence = sequence.strip()
    if not sequence:
        return None
    combo = _single_combination(sequence)
    if combo is None:
        return "Shortcuts with several steps can't be system-wide"
    if combo.keyboardModifiers().value & _MODIFIER_MASK:
        return None
    if _is_standalone_key(combo.key().value):
        return None
    keys = "Command, Option or Control" if sysinfo.IS_MACOS else "Ctrl, Alt or Meta"
    return f"Add {keys} (or use an F-key) to make it system-wide. Bare keys would break typing everywhere"


def global_shortcut_warning(sequence: str) -> str | None:
    """A softer heads-up: the hotkey is allowed but shadows a shortcut other apps commonly use."""
    combo = _single_combination(sequence.strip()) if sequence.strip() else None
    if combo is None or global_shortcut_problem(sequence) is not None:
        return None
    mods = combo.keyboardModifiers().value
    key = combo.key().value
    if sysinfo.IS_MACOS and _KEY_F1 <= key <= _KEY_F1 + 11:
        return "Hold fn as well, unless System Settings, Keyboard, makes F1 to F12 standard function keys"
    if mods & (_QT.KeyboardModifier.AltModifier.value | _QT.KeyboardModifier.MetaModifier.value):
        return None
    if mods & _QT.KeyboardModifier.ControlModifier.value and not _is_standalone_key(key):
        better = "Option or Control" if sysinfo.IS_MACOS else "Alt or Meta"  # Qt calls the Command key "Ctrl"
        return f"{_shown(sequence)} will also stop working in other apps while Clipz runs. {better} avoids that"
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
        if QtDBus is None:
            return False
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
            raise HotkeyError("KDE does not report when a hotkey is pressed")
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
# Windows: RegisterHotKey on a dedicated message-loop thread
# --------------------------------------------------------------------------------------------------

_MOD_ALT, _MOD_CONTROL, _MOD_SHIFT, _MOD_WIN, _MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_WM_HOTKEY, _WM_QUIT, _WM_USER, _PM_NOREMOVE = 0x0312, 0x0012, 0x0400, 0x0000
_ERROR_HOTKEY_ALREADY_REGISTERED = 1409


def _windows_vk_table() -> dict[int, int]:
    """Qt key code -> Windows virtual-key code for keys that do not map one-to-one."""
    k = QtCore.Qt.Key
    table: dict[int, int] = {
        k.Key_Backspace.value: 0x08, k.Key_Tab.value: 0x09, k.Key_Return.value: 0x0D, k.Key_Enter.value: 0x0D,
        k.Key_Escape.value: 0x1B, k.Key_Space.value: 0x20, k.Key_PageUp.value: 0x21, k.Key_PageDown.value: 0x22,
        k.Key_End.value: 0x23, k.Key_Home.value: 0x24, k.Key_Left.value: 0x25, k.Key_Up.value: 0x26,
        k.Key_Right.value: 0x27, k.Key_Down.value: 0x28, k.Key_Print.value: 0x2C, k.Key_Insert.value: 0x2D,
        k.Key_Delete.value: 0x2E, k.Key_Pause.value: 0x13, k.Key_ScrollLock.value: 0x91,
        k.Key_Semicolon.value: 0xBA, k.Key_Equal.value: 0xBB, k.Key_Comma.value: 0xBC, k.Key_Minus.value: 0xBD,
        k.Key_Period.value: 0xBE, k.Key_Slash.value: 0xBF, k.Key_QuoteLeft.value: 0xC0, k.Key_BracketLeft.value: 0xDB,
        k.Key_Backslash.value: 0xDC, k.Key_BracketRight.value: 0xDD, k.Key_Apostrophe.value: 0xDE,
    }
    for number in range(24):
        table[k.Key_F1.value + number] = 0x70 + number
    return table


def windows_hotkey(sequence: str) -> tuple[int, int] | None:
    """(modifier flags, virtual-key code) for a Qt key sequence, or None if it cannot be a Windows hotkey."""
    combo = _single_combination(sequence)
    if combo is None:
        return None
    key = combo.key().value
    if QtCore.Qt.Key.Key_A.value <= key <= QtCore.Qt.Key.Key_Z.value or QtCore.Qt.Key.Key_0.value <= key <= QtCore.Qt.Key.Key_9.value:
        vk = key  # letters and digits share their ASCII value with the virtual-key code
    else:
        vk = _windows_vk_table().get(key, 0)
    if not vk:
        return None
    mods = combo.keyboardModifiers()
    flags = 0
    if mods & QtCore.Qt.KeyboardModifier.AltModifier:
        flags |= _MOD_ALT
    if mods & QtCore.Qt.KeyboardModifier.ControlModifier:
        flags |= _MOD_CONTROL
    if mods & QtCore.Qt.KeyboardModifier.ShiftModifier:
        flags |= _MOD_SHIFT
    if mods & QtCore.Qt.KeyboardModifier.MetaModifier:
        flags |= _MOD_WIN
    return flags, vk


class WindowsHotkeyBackend(QtCore.QObject):
    """Registers system-wide hotkeys with Windows. Keys another program already owns are reported as conflicts."""

    activated = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._thread_id = 0

    @staticmethod
    def available() -> bool:
        return sysinfo.IS_WINDOWS

    def apply(self, actions: dict[str, tuple[str, str]]) -> dict[str, HotkeyState]:
        self.release()
        results: dict[str, HotkeyState] = {}
        wanted: dict[str, tuple[int, int, str]] = {}
        for action, (_label, sequence) in actions.items():
            if not sequence:
                results[action] = HotkeyState("off")
                continue
            parsed = windows_hotkey(sequence)
            if parsed is None:
                results[action] = HotkeyState("error", f"{sequence} can't be used as a Windows hotkey")
                continue
            wanted[action] = (parsed[0], parsed[1], sequence)
        if not wanted:
            return results
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._message_loop, args=(wanted, results, ready), daemon=True, name="clipz-hotkeys"
        )
        self._thread.start()
        if not ready.wait(5.0):
            for action in wanted:
                results.setdefault(action, HotkeyState("error", "Windows did not respond to the hotkey registration"))
        return results

    def release(self, *, remove: bool = False) -> None:
        thread, thread_id = self._thread, self._thread_id
        self._thread = None
        if thread is None or not thread.is_alive():
            return
        import ctypes

        ctypes.WinDLL("user32", use_last_error=True).PostThreadMessageW(thread_id, _WM_QUIT, 0, 0)  # type: ignore[attr-defined]
        thread.join(3.0)

    def _message_loop(
        self,
        wanted: dict[str, tuple[int, int, str]],
        results: dict[str, HotkeyState],
        ready: threading.Event,
    ) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
        self._thread_id = int(kernel32.GetCurrentThreadId())
        message = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, _WM_USER, _WM_USER, _PM_NOREMOVE)  # creates this thread's queue
        registered: dict[int, str] = {}
        try:
            for index, (action, (flags, vk, sequence)) in enumerate(wanted.items(), start=1):
                if user32.RegisterHotKey(None, index, flags | _MOD_NOREPEAT, vk):
                    registered[index] = action
                    results[action] = HotkeyState("active", f"{sequence} is registered with Windows")
                elif ctypes.get_last_error() == _ERROR_HOTKEY_ALREADY_REGISTERED:
                    results[action] = HotkeyState("conflict", f"{sequence} is already used by another program")
                else:
                    results[action] = HotkeyState("error", f"Windows refused {sequence}")
            ready.set()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == _WM_HOTKEY:
                    action = registered.get(int(message.wParam))
                    if action:
                        self.activated.emit(action)
        finally:
            ready.set()
            for hotkey_id in registered:
                user32.UnregisterHotKey(None, hotkey_id)


# --------------------------------------------------------------------------------------------------
# macOS: Carbon's RegisterEventHotKey, delivered through Qt's own event loop
# --------------------------------------------------------------------------------------------------


def _mac_key_table() -> dict[int, int]:
    """Qt key code -> macOS virtual key code for the keys that type no character."""
    k = QtCore.Qt.Key
    table = {
        k.Key_Return.value: 36, k.Key_Tab.value: 48, k.Key_Space.value: 49, k.Key_Backspace.value: 51,
        k.Key_Escape.value: 53, k.Key_Enter.value: 76, k.Key_Help.value: 114, k.Key_Insert.value: 114,
        k.Key_Home.value: 115, k.Key_PageUp.value: 116, k.Key_Delete.value: 117, k.Key_End.value: 119,
        k.Key_PageDown.value: 121, k.Key_Left.value: 123, k.Key_Right.value: 124, k.Key_Down.value: 125,
        k.Key_Up.value: 126,
    }  # fmt: skip
    function_keys = (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90)
    for number, code in enumerate(function_keys):
        table[k.Key_F1.value + number] = code
    return table


def mac_hotkey(sequence: str, characters: dict[str, int]) -> tuple[int, int] | None:
    """(virtual key code, modifiers) for a Qt key sequence. `characters` says which key types what."""
    from . import macos_hotkeys as carbon

    combo = _single_combination(sequence)
    if combo is None:
        return None
    key = combo.key().value
    code = _mac_key_table().get(key)
    if code is None and 32 < key <= 0x10FFFF:  # Qt writes a character key as its Unicode number
        code = characters.get(chr(key).lower())
    if code is None:
        return None
    mods = combo.keyboardModifiers()
    flags = 0
    for modifier, flag in (
        (QtCore.Qt.KeyboardModifier.ControlModifier, carbon.COMMAND),  # Qt swaps these two on a Mac
        (QtCore.Qt.KeyboardModifier.MetaModifier, carbon.CONTROL),
        (QtCore.Qt.KeyboardModifier.AltModifier, carbon.OPTION),
        (QtCore.Qt.KeyboardModifier.ShiftModifier, carbon.SHIFT),
    ):
        if mods & modifier:
            flags |= flag
    return code, flags


class MacHotkeyBackend(QtCore.QObject):
    """Registers system-wide hotkeys with macOS. Needs no permission. Has to be used from the main thread."""

    activated = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._keys: Any = None
        self._actions: dict[int, str] = {}

    @staticmethod
    def available() -> bool:
        return sysinfo.IS_MACOS

    def _on_pressed(self, number: int) -> None:
        action = self._actions.get(number)
        if action:
            self.activated.emit(action)

    def apply(self, actions: dict[str, tuple[str, str]]) -> dict[str, HotkeyState]:
        from . import macos_hotkeys as carbon

        self.release()
        results: dict[str, HotkeyState] = {}
        self._keys = carbon.HotKeys(self._on_pressed)
        characters, taken = carbon.key_codes(), carbon.system_shortcuts()
        for number, (action, (_label, sequence)) in enumerate(actions.items(), start=1):
            if not sequence:
                results[action] = HotkeyState("off")
                continue
            shown = _shown(sequence)
            parsed = mac_hotkey(sequence, characters)
            if parsed is None:
                results[action] = HotkeyState("error", f"{shown} can't be a system-wide hotkey on a Mac")
                continue
            if parsed in taken:
                results[action] = HotkeyState(
                    "conflict", f"macOS uses {shown} itself. Pick another one, or free it in System Settings, Keyboard"
                )
                continue
            error = self._keys.register(number, *parsed)
            if error == 0:
                self._actions[number] = action
                results[action] = HotkeyState("active", f"{shown} is registered with macOS")
            elif error == carbon.ALREADY_TAKEN:
                results[action] = HotkeyState("conflict", f"{shown} is already used by another app")
            else:
                results[action] = HotkeyState("error", f"macOS refused {shown} (error {error})")
        return results

    def release(self, *, remove: bool = False) -> None:
        self._actions = {}
        if self._keys is not None:
            self._keys.release()
            self._keys = None


# --------------------------------------------------------------------------------------------------
# Everything else: XDG desktop portal over pure-Python DBus wire protocol (zero external packages)
# --------------------------------------------------------------------------------------------------

_PORTAL_SERVICE = "org.freedesktop.portal.Desktop"
_PORTAL_PATH = "/org/freedesktop/portal/desktop"
_PORTAL_INTERFACE = "org.freedesktop.portal.GlobalShortcuts"
_REQUEST_INTERFACE = "org.freedesktop.portal.Request"
_SESSION_INTERFACE = "org.freedesktop.portal.Session"


class GlobalShortcutsPortal(QtCore.QObject):
    """Registers global shortcuts with the XDG desktop portal using Clipz's zero-dep DBus wire client."""

    activated = QtCore.pyqtSignal(str)
    registered = QtCore.pyqtSignal()
    failed = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._bus: Any = None
        self._lock = threading.Lock()
        self._session_handle = ""
        self._pending_requests: dict[str, Callable[[int, dict[str, Any]], None]] = {}
        self._shortcuts: dict[str, dict[str, str]] = {}
        self._generation = 0

    def register(self, shortcuts: dict[str, dict[str, str]]) -> None:
        if not shortcuts:
            raise ValueError("At least one global shortcut must be configured.")
        self._ensure_bus()
        with self._lock:
            self._shortcuts = dict(shortcuts)
            self._generation += 1
            generation = self._generation
            old_session, self._session_handle = self._session_handle, ""
        token = f"clipz_{uuid.uuid4().hex[:16]}"
        threading.Thread(
            target=self._create_session_async,
            args=(token, generation, old_session),
            name="clipz-portal-register",
            daemon=True,
        ).start()

    def close_session(self) -> None:
        with self._lock:
            self._generation += 1
        self._close_current_session()

    def shutdown(self) -> None:
        with self._lock:
            self._generation += 1
            self._session_handle = ""
        bus, self._bus = self._bus, None  # the portal ends the session together with the connection
        if bus is not None:
            bus.close()

    def _ensure_bus(self) -> None:
        if self._bus is not None and not self._bus.closed:
            return
        from .dbus_wire import DBusError, SessionBus

        try:
            bus = SessionBus(timeout=3.0)
            bus.add_signal_handler(
                self._on_dbus_signal,
                f"type='signal',sender='{_PORTAL_SERVICE}',interface='{_REQUEST_INTERFACE}',member='Response'",
            )
            bus.add_signal_handler(
                self._on_dbus_signal,
                f"type='signal',sender='{_PORTAL_SERVICE}',interface='{_PORTAL_INTERFACE}',member='Activated'",
            )
        except (DBusError, OSError) as exc:
            raise RuntimeError(f"This desktop offers no system-wide hotkeys: {exc}") from exc
        self._bus = bus

    def _expected_request_path(self, handle_token: str) -> str:
        from .dbus_wire import sender_token

        return f"/org/freedesktop/portal/desktop/request/{sender_token(self._bus.unique_name)}/{handle_token}"

    def _on_dbus_signal(self, msg: Any) -> None:
        if msg.interface == _REQUEST_INTERFACE and msg.member == "Response":
            with self._lock:
                callback = self._pending_requests.pop(msg.path, None)
            if callback is not None:
                code = int(msg.args[0]) if msg.args else 2
                results = msg.args[1] if len(msg.args) > 1 and isinstance(msg.args[1], dict) else {}
                callback(code, results)
        elif msg.interface == _PORTAL_INTERFACE and msg.member == "Activated" and len(msg.args) >= 2:
            if str(msg.args[0]) == self._session_handle:
                self.activated.emit(str(msg.args[1]))

    def _create_session_async(self, token: str, generation: int, old_session: str) -> None:
        from .dbus_wire import DBusError, Variant

        if old_session:
            self._close_portal_session(old_session)

        with self._lock:
            if generation != self._generation or self._bus is None:
                return
            req_token = f"{token}_request"
            expected_path = self._expected_request_path(req_token)
            handler = lambda response, results: self._on_session_created(response, results, generation)
            self._pending_requests[expected_path] = handler

        options = {
            "handle_token": Variant("s", req_token),
            "session_handle_token": Variant("s", f"{token}_session"),
        }
        try:
            reply = self._bus.call(
                _PORTAL_SERVICE,
                _PORTAL_PATH,
                _PORTAL_INTERFACE,
                "CreateSession",
                "a{sv}",
                [options],
                timeout=5.0,
            )
            actual_path = str(reply[0]) if reply else expected_path
            if actual_path != expected_path:
                with self._lock:
                    if expected_path in self._pending_requests:
                        self._pending_requests[actual_path] = handler
        except (DBusError, OSError, AttributeError, TypeError, ValueError) as exc:
            with self._lock:
                self._pending_requests.pop(expected_path, None)
            self.failed.emit(f"The desktop did not open a session for hotkeys: {exc}")

    def _on_session_created(
        self,
        response: int,
        results: dict[str, Any],
        generation: int,
    ) -> None:
        with self._lock:
            stale = generation != self._generation
            shortcuts_map = dict(self._shortcuts)
        if stale:
            stale_handle = results.get("session_handle")
            if stale_handle:
                threading.Thread(
                    target=self._close_portal_session, args=(str(stale_handle),), daemon=True
                ).start()
            return
        if response != 0:
            self.failed.emit("The desktop declined system-wide hotkeys for Clipz.")
            return
        session_handle = results.get("session_handle")
        if not session_handle:
            self.failed.emit("The desktop did not open a session for hotkeys.")
            return
        self._session_handle = str(session_handle)
        threading.Thread(
            target=self._bind_shortcuts_async,
            args=(self._session_handle, shortcuts_map, generation),
            name="clipz-portal-bind",
            daemon=True,
        ).start()

    def _bind_shortcuts_async(
        self,
        session_handle: str,
        shortcuts_map: dict[str, dict[str, str]],
        generation: int,
    ) -> None:
        from .dbus_wire import DBusError, ObjectPath, Variant

        if self._bus is None:
            return
        bind_token = f"clipz_{uuid.uuid4().hex[:16]}_bind"
        expected_bind_path = self._expected_request_path(bind_token)
        bind_handler = lambda bind_response, _bind_results: self._on_shortcuts_bound(bind_response, generation)
        with self._lock:
            if generation != self._generation:
                return
            self._pending_requests[expected_bind_path] = bind_handler

        shortcuts = [
            (
                shortcut_id,
                {
                    "description": Variant("s", details["description"]),
                    "preferred_trigger": Variant("s", details["preferred_trigger"]),
                },
            )
            for shortcut_id, details in shortcuts_map.items()
        ]
        options = {"handle_token": Variant("s", bind_token)}
        try:
            reply = self._bus.call(
                _PORTAL_SERVICE,
                _PORTAL_PATH,
                _PORTAL_INTERFACE,
                "BindShortcuts",
                "oa(sa{sv})sa{sv}",
                [ObjectPath(session_handle), shortcuts, "", options],
                timeout=10.0,
            )
            actual_bind_path = str(reply[0]) if reply else expected_bind_path
            if actual_bind_path != expected_bind_path:
                with self._lock:
                    if expected_bind_path in self._pending_requests:
                        self._pending_requests[actual_bind_path] = bind_handler
        except (DBusError, OSError, AttributeError, TypeError, ValueError) as exc:
            with self._lock:
                self._pending_requests.pop(expected_bind_path, None)
            self.failed.emit(f"The hotkeys could not be registered: {exc}")

    def _on_shortcuts_bound(self, response: int, generation: int) -> None:
        if generation != self._generation:
            return
        if response == 0:
            self.registered.emit()
        elif response == 1:
            self.failed.emit("The hotkeys were not approved.")
        else:
            self.failed.emit(f"The hotkeys could not be registered (portal response {response}).")

    def _close_current_session(self) -> None:
        with self._lock:
            session_handle = self._session_handle
            self._session_handle = ""
        if session_handle:
            self._close_portal_session(session_handle)

    def _close_portal_session(self, session_handle: str) -> None:
        from .dbus_wire import DBusError

        bus = self._bus
        if bus is None:
            return
        try:
            bus.call(_PORTAL_SERVICE, session_handle, _SESSION_INTERFACE, "Close", timeout=2.0)
        except (DBusError, OSError):
            pass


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
        self._native: WindowsHotkeyBackend | MacHotkeyBackend | None = None  # the system's own hotkey service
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

        if WindowsHotkeyBackend.available() or MacHotkeyBackend.available():
            self.backend = "Windows" if sysinfo.IS_WINDOWS else "macOS"
            self._apply_native(bindable)
        elif KGlobalAccelBackend.available():
            self.backend = "KDE Plasma"
            self._apply_kde(bindable)
        elif self._expects_kde() and self._kde_retries < 5:  # noqa: E501
            # Started at login before KDE's shortcut service was up; try again shortly.
            self._kde_retries += 1
            self.backend = "KDE Plasma"
            self.error = "Waiting for KDE's shortcut service"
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
        if self._native is not None:
            self._native.release()
        if self._kde is not None:
            self._kde.release(remove=remove)
        elif remove and KGlobalAccelBackend.available():
            # A previous run (or the portal) may have left registrations behind.
            KGlobalAccelBackend(self._component, "Clipz", self).release(remove=True)
        if self._portal is not None and remove:
            self._portal.close_session()

    def _apply_native(self, bindable: dict[str, str]) -> None:
        if self._native is None:
            self._native = MacHotkeyBackend(self) if MacHotkeyBackend.available() else WindowsHotkeyBackend(self)
            self._native.activated.connect(self.activated)
        request = {action: (label, bindable.get(action, "")) for action, label in HOTKEY_LABELS.items()}
        for action, state in self._native.apply(request).items():
            if state.status == "off" and self.states.get(action, HotkeyState("off")).status in {"inapp", "off"}:
                continue
            self.states[action] = state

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
