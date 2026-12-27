"""System-wide hotkeys on macOS through Carbon's RegisterEventHotKey.

It is the one API for this that needs no Accessibility or Input Monitoring permission. Presses arrive through the event
loop of the main thread, which Qt runs, so everything here belongs on that thread.
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import POINTER, byref, c_int32, c_long, c_ubyte, c_uint8, c_uint16, c_uint32, c_ulong, c_void_p
from typing import Any

from .macos import library

COMMAND, SHIFT, OPTION, CONTROL = 0x0100, 0x0200, 0x0800, 0x1000
ALREADY_TAKEN = -9878  # eventHotKeyExistsErr
_EXCLUSIVE = 1
_UTF8 = 0x08000100
_KEY_CODES = 128
_ANSI_KEYBOARD = 40

# Where the characters sit on a US keyboard. Only for characters that the keyboard in use cannot type on their own.
_US_KEYS: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
    "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27,
    "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41,
    "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
}  # fmt: skip


class _HotKeyID(ctypes.Structure):
    _fields_ = [("signature", c_uint32), ("id", c_uint32)]


class _EventType(ctypes.Structure):
    _fields_ = [("event_class", c_uint32), ("kind", c_uint32)]


_Handler = ctypes.CFUNCTYPE(c_int32, c_void_p, c_void_p, c_void_p)


def _four(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


_SIGNATURE = _four("Clpz")


def _carbon() -> Any:
    carbon = library("Carbon")
    carbon.GetApplicationEventTarget.restype = c_void_p
    carbon.InstallEventHandler.argtypes = [c_void_p, _Handler, c_ulong, POINTER(_EventType), c_void_p, POINTER(c_void_p)]
    carbon.RemoveEventHandler.argtypes = [c_void_p]
    carbon.RegisterEventHotKey.argtypes = [c_uint32, c_uint32, _HotKeyID, c_void_p, c_uint32, POINTER(c_void_p)]
    carbon.UnregisterEventHotKey.argtypes = [c_void_p]
    carbon.GetEventParameter.argtypes = [c_void_p, c_uint32, c_uint32, c_void_p, c_ulong, c_void_p, c_void_p]
    return carbon


class HotKeys:
    """The hotkeys this process has registered. `pressed` is called with the number of the one that was hit."""

    def __init__(self, pressed: Callable[[int], None]) -> None:
        self._pressed = pressed
        self._references: list[c_void_p] = []
        self._handler_reference = c_void_p()
        self._handler = _Handler(self._on_event)  # Carbon keeps only the address, so this must stay alive

    def _on_event(self, _next: int, event: int, _data: int) -> int:
        key = _HotKeyID()
        size = ctypes.sizeof(key)
        if _carbon().GetEventParameter(event, _four("----"), _four("hkid"), None, size, None, byref(key)) == 0:
            if key.signature == _SIGNATURE:
                self._pressed(int(key.id))
        return 0

    def register(self, number: int, key_code: int, modifiers: int) -> int:
        """0 when it worked, ALREADY_TAKEN when another app has this key, or another macOS error number."""
        carbon = _carbon()
        target = carbon.GetApplicationEventTarget()
        if not self._handler_reference:
            pressed = _EventType(_four("keyb"), 5)  # kEventClassKeyboard, kEventHotKeyPressed
            error = carbon.InstallEventHandler(target, self._handler, 1, byref(pressed), None, byref(self._handler_reference))
            if error:
                return int(error)
        reference = c_void_p()
        identity = _HotKeyID(_SIGNATURE, number)
        error = carbon.RegisterEventHotKey(key_code, modifiers, identity, target, _EXCLUSIVE, byref(reference))
        if not error:
            self._references.append(reference)
        return int(error)

    def release(self) -> None:
        for reference in self._references:
            _carbon().UnregisterEventHotKey(reference)
        self._references = []
        if self._handler_reference:
            _carbon().RemoveEventHandler(self._handler_reference)
            self._handler_reference = c_void_p()


def key_codes() -> dict[str, int]:
    """Which key types which character on the keyboard in use: "a" is somewhere else on a French one."""
    codes = dict(_US_KEYS)
    carbon, foundation = library("Carbon"), library("CoreFoundation")
    carbon.TISCopyCurrentASCIICapableKeyboardLayoutInputSource.restype = c_void_p
    carbon.TISGetInputSourceProperty.restype = c_void_p
    carbon.TISGetInputSourceProperty.argtypes = [c_void_p, c_void_p]
    foundation.CFDataGetBytePtr.restype = c_void_p
    foundation.CFDataGetBytePtr.argtypes = [c_void_p]
    foundation.CFRelease.argtypes = [c_void_p]
    carbon.UCKeyTranslate.argtypes = [
        c_void_p, c_uint16, c_uint16, c_uint32, c_uint32, c_uint32, POINTER(c_uint32), c_ulong, POINTER(c_ulong), POINTER(c_uint16),
    ]  # fmt: skip
    source = carbon.TISCopyCurrentASCIICapableKeyboardLayoutInputSource()
    if not source:
        return codes
    data = carbon.TISGetInputSourceProperty(source, c_void_p.in_dll(carbon, "kTISPropertyUnicodeKeyLayoutData"))
    layout = foundation.CFDataGetBytePtr(data) if data else None
    typed: dict[str, int] = {}
    for code in range(_KEY_CODES) if layout else ():
        dead_keys, length = c_uint32(0), c_ulong(0)
        text = (c_uint16 * 4)()
        # 3 = kUCKeyActionDisplay, 1 = kUCKeyTranslateNoDeadKeysMask
        error = carbon.UCKeyTranslate(layout, code, 3, 0, _ANSI_KEYBOARD, 1, byref(dead_keys), 4, byref(length), text)
        if error == 0 and length.value == 1 and text[0] > 32 and text[0] != 127:
            typed.setdefault(chr(text[0]).lower(), code)
    foundation.CFRelease(source)
    # The number pad types digits too, but nobody means those keys.
    return {**codes, **{char: code for char, code in typed.items() if not (65 <= code <= 92)}}


def system_shortcuts() -> set[tuple[int, int]]:
    """(key code, modifiers) of every shortcut that is switched on in System Settings, such as Command and Space."""
    carbon, foundation = library("Carbon"), library("CoreFoundation")
    foundation.CFArrayGetCount.restype, foundation.CFArrayGetCount.argtypes = c_long, [c_void_p]
    foundation.CFArrayGetValueAtIndex.restype = c_void_p
    foundation.CFArrayGetValueAtIndex.argtypes = [c_void_p, c_long]
    foundation.CFDictionaryGetValue.restype = c_void_p
    foundation.CFDictionaryGetValue.argtypes = [c_void_p, c_void_p]
    foundation.CFNumberGetValue.restype = c_uint8
    foundation.CFNumberGetValue.argtypes = [c_void_p, c_long, c_void_p]
    foundation.CFBooleanGetValue.restype, foundation.CFBooleanGetValue.argtypes = c_ubyte, [c_void_p]
    foundation.CFStringCreateWithCString.restype = c_void_p
    foundation.CFStringCreateWithCString.argtypes = [c_void_p, ctypes.c_char_p, c_uint32]
    foundation.CFRelease.argtypes = [c_void_p]

    rows = c_void_p()
    if carbon.CopySymbolicHotKeys(byref(rows)) != 0 or not rows:
        return set()
    names = [b"kHISymbolicHotKeyCode", b"kHISymbolicHotKeyModifiers", b"kHISymbolicHotKeyEnabled"]
    keys = [foundation.CFStringCreateWithCString(None, name, _UTF8) for name in names]
    found: set[tuple[int, int]] = set()
    for index in range(foundation.CFArrayGetCount(rows)):
        code, modifiers, enabled = (foundation.CFDictionaryGetValue(foundation.CFArrayGetValueAtIndex(rows, index), key) for key in keys)
        if not (code and modifiers and enabled and foundation.CFBooleanGetValue(enabled)):
            continue
        numbers = [c_int32(0), c_int32(0)]
        for number, value in zip(numbers, (code, modifiers)):
            foundation.CFNumberGetValue(value, 3, byref(number))  # kCFNumberSInt32Type
        if 0 <= numbers[0].value < _KEY_CODES:
            found.add((numbers[0].value, numbers[1].value & (COMMAND | SHIFT | OPTION | CONTROL)))
    for reference in [*keys, rows]:
        foundation.CFRelease(reference)
    return found
