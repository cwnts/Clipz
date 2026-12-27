"""Puts a window on top of a running game without touching the game.

Nothing is ever injected into a game: that is exactly what anti-cheat systems look for. Every desktop has its own
polite way to show something above a full-screen window, and `pick()` returns the best one that really works here:

* Wayland with wlr-layer-shell (KDE Plasma, Hyprland, Sway, niri, COSMIC): a surface on the overlay layer.
* X11 and XWayland: a window the window manager leaves alone, which borrows the keyboard and hands it back.
* Other Wayland desktops, such as GNOME: an ordinary window that covers the screen.
* Windows: a topmost tool window that recordings can't see. The game has to run borderless or windowed.
* macOS: a panel above full-screen apps.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import os
import sys
from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets, sip

Qt = QtCore.Qt

CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")


def screen_in_use() -> QtGui.QScreen | None:
    """The screen the player is looking at, going by the pointer."""
    return QtGui.QGuiApplication.screenAt(QtGui.QCursor.pos()) or QtGui.QGuiApplication.primaryScreen()


class Surface:
    """An ordinary topmost window: works everywhere, and is what the special cases below fall back to."""

    name = "window"
    recorded = True  # whether a recording of the screen shows the overlay
    corners = True  # whether small messages can be placed in a corner without taking the keyboard
    settle = 200  # ms until a hidden window has really left the screen: desktops like to fade windows out
    flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint

    # -------------------------------------------------------------- what the overlay asks for

    def show_full(self, widget: QtWidgets.QWidget) -> None:
        """Cover the screen and take the keyboard and the mouse."""
        self._prepare(widget, self.flags)
        self._cover(widget)
        widget.show()
        widget.raise_()
        widget.activateWindow()

    def show_corner(self, widget: QtWidgets.QWidget, corner: str) -> None:
        """Show a message window flush with a corner. It never takes the keyboard, and clicks go through it."""
        passive = Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput
        widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._prepare(widget, self.flags | passive)
        self._into_corner(widget, corner)
        widget.show()
        widget.raise_()

    def hide(self, widget: QtWidgets.QWidget, *, give_back: bool = True) -> None:
        """Take the window away. `give_back` returns the keyboard to whatever had it before."""
        widget.hide()

    # -------------------------------------------------------------- the pieces

    def _prepare(self, widget: QtWidgets.QWidget, flags: Qt.WindowType) -> None:
        """Set the window up once, before the desktop has seen it."""
        if widget.property("surface") == self.name:
            return
        widget.setProperty("surface", self.name)
        widget.setWindowFlags(flags)
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def _cover(self, widget: QtWidgets.QWidget) -> None:
        screen = screen_in_use()
        if screen is not None:
            widget.setGeometry(screen.geometry())

    def _into_corner(self, widget: QtWidgets.QWidget, corner: str) -> None:
        screen = screen_in_use()
        if screen is None:
            return
        area = screen.geometry()
        x = area.left() if corner.endswith("left") else area.right() + 1 - widget.width()
        y = area.top() if corner.startswith("top") else area.bottom() + 1 - widget.height()
        widget.move(x, y)


# ------------------------------------------------------------------ Wayland


@functools.cache
def wayland_globals() -> set[str]:
    """The protocols this compositor offers, asked over a short connection of our own."""
    try:
        lib = ctypes.CDLL("libwayland-client.so.0")
        lib.wl_display_connect.argtypes, lib.wl_display_connect.restype = [ctypes.c_char_p], ctypes.c_void_p
        lib.wl_proxy_marshal_constructor.restype = ctypes.c_void_p
        lib.wl_proxy_marshal_constructor.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        lib.wl_proxy_add_listener.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        lib.wl_display_roundtrip.argtypes = [ctypes.c_void_p]
        lib.wl_proxy_destroy.argtypes = lib.wl_display_disconnect.argtypes = [ctypes.c_void_p]
        lib.wl_proxy_destroy.restype = lib.wl_display_disconnect.restype = None
        registry_type = ctypes.addressof(ctypes.c_char.in_dll(lib, "wl_registry_interface"))
    except (OSError, AttributeError, ValueError):
        return set()

    found: set[str] = set()
    on_global = ctypes.CFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32
    )(lambda _data, _registry, _name, interface, _version: found.add(interface.decode("ascii", "replace")))
    on_gone = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)(lambda *_args: None)
    listener = (ctypes.c_void_p * 2)(ctypes.cast(on_global, ctypes.c_void_p), ctypes.cast(on_gone, ctypes.c_void_p))

    display = lib.wl_display_connect(None)
    if not display:
        return set()
    try:
        registry = lib.wl_proxy_marshal_constructor(display, 1, registry_type, None)  # wl_display.get_registry
        if registry:
            lib.wl_proxy_add_listener(registry, listener, None)
            lib.wl_display_roundtrip(display)
            lib.wl_proxy_destroy(registry)
    finally:
        lib.wl_display_disconnect(display)
    return found


def _layer_shell() -> Any:
    """LayerShellQt's `Window::get`, or None where this Qt or this compositor can't use it.

    The library must belong to the very Qt that is running. A PyQt6 from PyPI, or one packed into an app bundle,
    brings its own Qt, and loading the system's library next to it would pull in a second one and crash.
    """
    folder = Path(QtCore.QLibraryInfo.path(QtCore.QLibraryInfo.LibraryPath.LibrariesPath))
    library = next((p for p in (folder / "libLayerShellQtInterface.so.6", folder / "libLayerShellQtInterface.so") if p.exists()), None)
    if library is None or "zwlr_layer_shell_v1" not in wayland_globals():
        return None
    try:
        get = ctypes.CDLL(str(library))._ZN12LayerShellQt6Window3getEP7QWindow
    except (OSError, AttributeError):
        return None
    get.argtypes, get.restype = [ctypes.c_void_p], ctypes.c_void_p
    return get


class LayerShellSurface(Surface):
    name = "layer-shell"
    flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint

    _TOP, _BOTTOM, _LEFT, _RIGHT = 1, 2, 4, 8
    _OVERLAY = 3  # the topmost layer, above full-screen windows
    _NO_KEYBOARD, _ALL_KEYS = 0, 1

    def __init__(self, get: Any) -> None:
        self._get = get
        # KWin goes by the name of a surface. It animates the ones it doesn't know when they close, which takes 200 ms
        # that would still show the overlay in a screenshot; a "utility" is gone with the next frame.
        self._names = {}
        if "org_kde_plasma_shell" in wayland_globals():
            self._names = {"clipz-overlay": "utility", "clipz-message": "utility"}
            self.settle = 60

    def show_full(self, widget: QtWidgets.QWidget) -> None:
        self._prepare(widget, self.flags)
        self._cover(widget)  # only a first guess: anchored to all four edges, the compositor decides the size
        self._configure(widget, self._TOP | self._BOTTOM | self._LEFT | self._RIGHT, self._ALL_KEYS, "clipz-overlay")
        widget.show()

    def show_corner(self, widget: QtWidgets.QWidget, corner: str) -> None:
        widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._prepare(widget, self.flags | Qt.WindowType.WindowTransparentForInput)
        edges = (self._TOP if corner.startswith("top") else self._BOTTOM) | (
            self._LEFT if corner.endswith("left") else self._RIGHT
        )
        self._configure(widget, edges, self._NO_KEYBOARD, "clipz-message")
        widget.show()

    def _configure(self, widget: QtWidgets.QWidget, edges: int, keyboard: int, scope: str) -> None:
        widget.winId()  # the native window has to exist before it can become a layer surface
        handle = widget.windowHandle()
        if handle is None:
            return
        layer = sip.wrapinstance(self._get(sip.unwrapinstance(handle)), QtCore.QObject)
        widget.layer_surface = layer  # type: ignore[attr-defined]  # Qt frees it too early without a reference
        # These are only ever written: PyQt can't convert the library's enums back.
        layer.setProperty("layer", self._OVERLAY)
        layer.setProperty("anchors", edges)
        layer.setProperty("exclusionZone", -1)  # run under panels instead of making room for them
        layer.setProperty("keyboardInteractivity", keyboard)
        layer.setProperty("scope", self._names.get(scope, scope))
        if not layer.setProperty("wantsToBeOnActiveScreen", True):
            layer.setProperty("screenConfiguration", 1)  # what LayerShellQt called it before 6.5


class WaylandSurface(Surface):
    """Wayland without layer-shell. A window can't place itself there, so there are no corner messages."""

    name = "wayland"
    corners = False
    flags = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint

    def show_full(self, widget: QtWidgets.QWidget) -> None:
        self._prepare(widget, self.flags)
        self._cover(widget)
        if "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower():
            widget.showMaximized()  # GNOME paints black behind a see-through full-screen window
        else:
            widget.showFullScreen()
        widget.raise_()
        widget.activateWindow()


# ------------------------------------------------------------------ X11


class _XFocus:
    """Remembers which X11 window has the keyboard and gives it back, over a small connection of its own."""

    _CURRENT_TIME = 0
    _REVERT_TO_PARENT = 2

    def __init__(self) -> None:
        self._xcb: Any = None
        self._connection: Any = None
        self._window = 0
        try:
            xcb = ctypes.CDLL("libxcb.so.1")
            xcb.xcb_connect.argtypes, xcb.xcb_connect.restype = [ctypes.c_char_p, ctypes.c_void_p], ctypes.c_void_p
            xcb.xcb_connection_has_error.argtypes = [ctypes.c_void_p]
            xcb.xcb_get_input_focus.argtypes, xcb.xcb_get_input_focus.restype = [ctypes.c_void_p], ctypes.c_uint
            xcb.xcb_get_input_focus_reply.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p]
            xcb.xcb_get_input_focus_reply.restype = ctypes.c_void_p
            xcb.xcb_set_input_focus.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint32, ctypes.c_uint32]
            xcb.xcb_set_input_focus.restype = ctypes.c_uint
            xcb.xcb_disconnect.argtypes, xcb.xcb_disconnect.restype = [ctypes.c_void_p], None
        except (OSError, AttributeError):
            return
        self._xcb = xcb

    def _focused(self) -> int:
        reply = self._xcb.xcb_get_input_focus_reply(
            self._connection, self._xcb.xcb_get_input_focus(self._connection), None
        )
        if not reply:
            return 0
        window = ctypes.c_uint32.from_address(reply + 8).value
        libc = ctypes.CDLL(None)
        libc.free.argtypes = [ctypes.c_void_p]
        libc.free(reply)
        return window

    def remember(self) -> None:
        self.forget()
        if self._xcb is None:
            return
        self._connection = self._xcb.xcb_connect(None, None)
        if self._xcb.xcb_connection_has_error(self._connection):
            self.forget()
            return
        self._window = self._focused()

    def give_back(self) -> None:
        if self._connection is not None and self._window > 1:  # 0 is nothing and 1 the pointer's window
            self._xcb.xcb_set_input_focus(self._connection, self._REVERT_TO_PARENT, self._window, self._CURRENT_TIME)
            self._focused()  # wait until the server has done it
        self.forget()

    def forget(self) -> None:
        if self._connection is not None:
            self._xcb.xcb_disconnect(self._connection)
        self._connection, self._window = None, 0


class X11Surface(Surface):
    """Window managers keep normal windows below a full-screen game, so the overlay steps outside their care."""

    name = "x11"
    flags = (
        Qt.WindowType.X11BypassWindowManagerHint
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
    )

    def __init__(self) -> None:
        self._focus = _XFocus()

    def show_full(self, widget: QtWidgets.QWidget) -> None:
        self._focus.remember()
        super().show_full(widget)

    def hide(self, widget: QtWidgets.QWidget, *, give_back: bool = True) -> None:
        if give_back:
            self._focus.give_back()
        else:
            self._focus.forget()
        widget.hide()


# ------------------------------------------------------------------ Windows


class WindowsSurface(Surface):
    name = "windows"

    _HIDDEN_FROM_CAPTURE = 0x11  # WDA_EXCLUDEFROMCAPTURE, Windows 10 2004 and newer
    _TOPMOST = -1
    _KEEP_PLACE = 0x0001 | 0x0002 | 0x0010  # no resize, no move, no activation

    def __init__(self) -> None:
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        user32.GetForegroundWindow.argtypes, user32.GetForegroundWindow.restype = [], ctypes.c_void_p
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, *[ctypes.c_int] * 4, ctypes.c_uint32]
        self._user32 = user32
        self._game: int | None = None
        self.recorded = False

    def show_full(self, widget: QtWidgets.QWidget) -> None:
        self._game = self._user32.GetForegroundWindow()
        super().show_full(widget)
        self._on_top(widget)
        self._user32.SetForegroundWindow(int(widget.winId()))

    def show_corner(self, widget: QtWidgets.QWidget, corner: str) -> None:
        super().show_corner(widget, corner)
        self._on_top(widget)

    def _on_top(self, widget: QtWidgets.QWidget) -> None:
        handle = int(widget.winId())
        self.recorded = not self._user32.SetWindowDisplayAffinity(handle, self._HIDDEN_FROM_CAPTURE)
        self._user32.SetWindowPos(handle, self._TOPMOST, 0, 0, 0, 0, self._KEEP_PLACE)

    def hide(self, widget: QtWidgets.QWidget, *, give_back: bool = True) -> None:
        if give_back and self._game:
            self._user32.SetForegroundWindow(self._game)
        self._game = None
        widget.hide()


# ------------------------------------------------------------------ macOS


class MacSurface(Surface):
    """Qt already makes an NSPanel for a tool window; these few settings lift it above full-screen games."""

    name = "macos"

    _ABOVE_EVERYTHING = 1000  # NSScreenSaverWindowLevel
    _EVERY_SPACE = 1 << 0 | 1 << 4 | 1 << 8  # canJoinAllSpaces, stationary, fullScreenAuxiliary
    _NOT_ACTIVATING = 1 << 7  # NSWindowStyleMaskNonactivatingPanel: the game stays the active app

    def __init__(self) -> None:
        self._objc = ctypes.CDLL(ctypes.util.find_library("objc") or "/usr/lib/libobjc.A.dylib")
        self._objc.sel_registerName.argtypes, self._objc.sel_registerName.restype = [ctypes.c_char_p], ctypes.c_void_p
        self._objc.objc_getClass.argtypes, self._objc.objc_getClass.restype = [ctypes.c_char_p], ctypes.c_void_p

    def _send(self, target: Any, message: str, *arguments: tuple[Any, Any], result: Any = None) -> Any:
        """[target message:…]; every argument comes with its C type because each call has its own signature."""
        selector = self._objc.sel_registerName(message.encode("ascii"))
        kinds = [kind for kind, _value in arguments]
        function = ctypes.CFUNCTYPE(result, ctypes.c_void_p, ctypes.c_void_p, *kinds)(("objc_msgSend", self._objc))
        return function(target, selector, *(value for _kind, value in arguments))

    def _try(self, target: Any, message: str, *arguments: tuple[Any, Any]) -> None:
        selector = self._objc.sel_registerName(message.encode("ascii"))
        if self._send(target, "respondsToSelector:", (ctypes.c_void_p, selector), result=ctypes.c_bool):
            self._send(target, message, *arguments)

    def _lift(self, widget: QtWidgets.QWidget) -> Any:
        view = ctypes.c_void_p(int(widget.winId()))
        window = self._send(view, "window", result=ctypes.c_void_p)
        if not window:
            return None
        panel = self._objc.objc_getClass(b"NSPanel")
        if self._send(window, "isKindOfClass:", (ctypes.c_void_p, panel), result=ctypes.c_bool):
            style = self._send(window, "styleMask", result=ctypes.c_ulong)
            self._try(window, "setStyleMask:", (ctypes.c_ulong, style | self._NOT_ACTIVATING))
        self._try(window, "setLevel:", (ctypes.c_long, self._ABOVE_EVERYTHING))
        self._try(window, "setCollectionBehavior:", (ctypes.c_ulong, self._EVERY_SPACE))
        self._try(window, "setSharingType:", (ctypes.c_ulong, 0))  # not in recordings, where macOS still honours it
        self._try(window, "setHidesOnDeactivate:", (ctypes.c_bool, False))
        return window

    def show_full(self, widget: QtWidgets.QWidget) -> None:
        widget.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self._prepare(widget, self.flags)
        self._cover(widget)
        window = self._lift(widget)
        widget.show()
        widget.raise_()
        if window:
            self._try(window, "makeKeyAndOrderFront:", (ctypes.c_void_p, None))
        widget.activateWindow()

    def show_corner(self, widget: QtWidgets.QWidget, corner: str) -> None:
        widget.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        super().show_corner(widget, corner)
        window = self._lift(widget)
        if window:
            self._try(window, "setIgnoresMouseEvents:", (ctypes.c_bool, True))
            self._try(window, "orderFrontRegardless")


# ------------------------------------------------------------------ choosing


def pick() -> Surface:
    """The best surface for this desktop. `CLIPZ_OVERLAY=window` forces the plain one, should another misbehave."""
    platform = QtGui.QGuiApplication.platformName().lower()
    wanted = os.environ.get("CLIPZ_OVERLAY", "").lower()
    try:
        if platform.startswith("wayland"):
            get = _layer_shell() if wanted in ("", "layer-shell") else None
            return LayerShellSurface(get) if get is not None else WaylandSurface()
        if wanted == "window":
            return Surface()
        if platform == "xcb":
            return X11Surface()
        if platform == "windows":
            return WindowsSurface()
        if platform == "cocoa":
            return MacSurface()
    except (OSError, AttributeError, ValueError) as exc:
        print(f"[clipz] Using a plain window for the overlay: {exc}", file=sys.stderr, flush=True)
    return Surface()
