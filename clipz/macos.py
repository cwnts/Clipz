"""What Clipz needs from macOS: processes, the app in front, privacy permissions, displays and the capture helper.

System libraries are called through ctypes and the rest goes through commands that ship with every Mac, so the engine
needs no extra packages. Libraries load on first use, which keeps this module importable on other systems.
"""

from __future__ import annotations

import functools
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BUNDLE_ID = "io.github.cwnts.clipz"
HELPER = "clipz-audio"  # built from packaging/macos/clipz-audio.swift
HELPER_NO_PERMISSION = 77
HELPER_STOPPED_BY_USER = 78

_PRIVACY_PANES = {"screen": "Privacy_ScreenCapture", "microphone": "Privacy_Microphone"}
_UTF8 = 0x08000100


class PermissionNeeded(RuntimeError):
    """macOS refuses something until the user allows it in System Settings."""


@functools.lru_cache(maxsize=None)
def library(name: str) -> Any:
    """A system framework by name, or the C library for "System"."""
    import ctypes

    if name == "System":
        return ctypes.CDLL(None, use_errno=True)
    return ctypes.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")


def _run(cmd: list[str], timeout: float = 5.0) -> str:
    """Output of a short command, or "" when it fails for any reason."""
    try:
        result = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


@functools.lru_cache(maxsize=1)
def version() -> tuple[int, int]:
    """(15, 5) for macOS 15.5."""
    numbers = [int(part) for part in re.findall(r"\d+", platform.mac_ver()[0])[:2]]
    return (numbers + [0, 0])[0], (numbers + [0, 0])[1]


# --------------------------------------------------------------------------------------------------
# Processes
# --------------------------------------------------------------------------------------------------


def list_pids() -> list[int]:
    import ctypes

    system = library("System")
    system.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
    count = system.proc_listallpids(None, 0)
    if count <= 0:
        return []
    pids = (ctypes.c_int * (count + 128))()  # a few more may start in the meantime
    found = system.proc_listallpids(pids, ctypes.sizeof(pids))
    return [pid for pid in pids[: max(0, found)] if pid > 0]


def process_path(pid: int) -> str:
    """Full path of the program a process runs, or ""."""
    import ctypes

    system = library("System")
    system.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    buffer = ctypes.create_string_buffer(4096)
    length = system.proc_pidpath(pid, buffer, len(buffer))
    return os.fsdecode(buffer.raw[:length]) if length > 0 else ""


def parse_process_arguments(raw: bytes) -> list[str]:
    """The command line inside a KERN_PROCARGS2 block: argument count, program path, padding, then the arguments."""
    count = int.from_bytes(raw[:4], sys.byteorder)
    _program, _, rest = raw[4:].partition(b"\0")
    return [part.decode("utf-8", errors="ignore") for part in rest.lstrip(b"\0").split(b"\0")[:count]]


def process_argv(pid: int) -> list[str] | None:
    """The command line of one of the user's own processes, or None if it is gone or not theirs."""
    import ctypes

    system = library("System")
    system.sysctl.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ]  # fmt: skip
    limit = ctypes.c_int(0)
    size = ctypes.c_size_t(ctypes.sizeof(limit))
    if system.sysctl((ctypes.c_int * 2)(1, 8), 2, ctypes.byref(limit), ctypes.byref(size), None, 0) != 0:  # KERN_ARGMAX
        limit.value = 1 << 20
    buffer = ctypes.create_string_buffer(limit.value)
    size = ctypes.c_size_t(limit.value)
    if system.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, buffer, ctypes.byref(size), None, 0) != 0:  # KERN_PROCARGS2
        return None
    return parse_process_arguments(buffer.raw[: size.value]) if size.value > 4 else None


# --------------------------------------------------------------------------------------------------
# Apps
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AppBundle:
    path: Path
    name: str
    bundle_id: str
    category: str

    @property
    def is_game(self) -> bool:
        """Games say so themselves: public.app-category.games, .action-games, .puzzle-games and so on."""
        return self.category.endswith(("app-category.games", "-games"))


@functools.lru_cache(maxsize=256)
def app_bundle(image_path: str) -> AppBundle | None:
    """The .app a program belongs to, with what its Info.plist says about it."""
    for folder in Path(image_path).parents:
        if folder.suffix.lower() != ".app":
            continue
        try:
            with (folder / "Contents" / "Info.plist").open("rb") as fh:
                info = plistlib.load(fh)
        except (OSError, ValueError, plistlib.InvalidFileException):
            info = {}
        if not isinstance(info, dict):
            info = {}
        return AppBundle(
            path=folder,
            name=str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or folder.stem),
            bundle_id=str(info.get("CFBundleIdentifier") or ""),
            category=str(info.get("LSApplicationCategoryType") or "").lower(),
        )
    return None


def front_app() -> tuple[int, str] | None:
    """(pid, name) of the app the user is in. Asked from a fresh process, because a long-running one sees old answers."""
    front = _run(["lsappinfo", "front"])
    if not front.startswith("ASN:"):
        return None
    info = _run(["lsappinfo", "info", "-only", "pid,name", front])
    pid = re.search(r'"pid"=(\d+)', info)
    if pid is None:
        return None
    name = re.search(r'"LSDisplayName"="([^"\n]*)"', info)
    return int(pid.group(1)), name.group(1).strip() if name else ""


# --------------------------------------------------------------------------------------------------
# The capture helper
# --------------------------------------------------------------------------------------------------


def helper_path() -> str | None:
    """The bundled ScreenCaptureKit helper. It needs macOS 13."""
    return shutil.which(HELPER) if version() >= (13, 0) else None


def helper_status() -> dict[str, Any]:
    """Permissions, displays and microphones as a new process sees them. Empty without the helper."""
    path = helper_path()
    if path is None:
        return {}
    try:
        data = json.loads(_run([path, "status"], timeout=10.0) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def displays() -> list[dict[str, Any]]:
    """Every display as {number, width, height, main}, the main one first. `number` is what recorder.capture_target takes."""
    import ctypes

    graphics = library("CoreGraphics")
    graphics.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
    graphics.CGMainDisplayID.restype = ctypes.c_uint32
    graphics.CGDisplayModeRelease.argtypes = [ctypes.c_void_p]
    ids = (ctypes.c_uint32 * 16)()
    count = ctypes.c_uint32(0)
    if graphics.CGGetActiveDisplayList(16, ids, ctypes.byref(count)) != 0:
        return []
    main = graphics.CGMainDisplayID()
    ordered = sorted(ids[: count.value], key=lambda display: display != main)
    result = []
    for number, display in enumerate(ordered, start=1):
        size = [0, 0]
        mode = graphics.CGDisplayCopyDisplayMode(display)
        if mode:
            for index, name in enumerate(("CGDisplayModeGetPixelWidth", "CGDisplayModeGetPixelHeight")):
                function = getattr(graphics, name)
                function.restype, function.argtypes = ctypes.c_size_t, [ctypes.c_void_p]
                size[index] = int(function(mode))
            graphics.CGDisplayModeRelease(mode)
        result.append({"number": number, "width": size[0], "height": size[1], "main": display == main})
    return result


def display_number(target: object) -> int:
    """Which display recorder.capture_target means: "2" is the second one, everything else the main display."""
    text = str(target or "").strip()
    return max(1, int(text)) if text.isdigit() else 1


def microphones() -> list[str]:
    """Names of the connected microphones."""
    return [str(entry.get("name")) for entry in helper_status().get("microphones", []) if entry.get("name")]


# --------------------------------------------------------------------------------------------------
# Privacy permissions
# --------------------------------------------------------------------------------------------------

_fresh_lock = threading.Lock()
_fresh_answer: tuple[float, bool] = (float("-inf"), False)
_asked_for_screen = False

_PREFLIGHT = (
    "import ctypes, sys; g = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics'); "
    "g.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool; sys.exit(0 if g.CGPreflightScreenCaptureAccess() else 1)"
)


def _screen_access(function: str) -> bool:
    import ctypes

    call = getattr(library("CoreGraphics"), function)
    call.restype = ctypes.c_bool
    return bool(call())


def _ask_new_process() -> bool:
    """A process that was once refused keeps hearing "no" until it restarts, so let a new one ask."""
    if helper_path():
        return bool(helper_status().get("screen"))
    if getattr(sys, "frozen", False):
        return False
    try:
        return subprocess.run([sys.executable, "-c", _PREFLIGHT], timeout=10.0, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def screen_allowed() -> bool:
    """Whether macOS lets Clipz record the screen right now."""
    global _fresh_answer
    if _screen_access("CGPreflightScreenCaptureAccess"):
        return True
    with _fresh_lock:
        asked_at, answer = _fresh_answer
        if time.monotonic() - asked_at > 2.0:
            answer = _ask_new_process()
            _fresh_answer = (time.monotonic(), answer)
        return answer


def require_screen_access() -> None:
    """Raise PermissionNeeded with instructions unless the screen may be recorded. macOS shows its own prompt once."""
    global _asked_for_screen
    if screen_allowed():
        return
    if not _asked_for_screen:
        _asked_for_screen = True
        if _screen_access("CGRequestScreenCaptureAccess"):
            return
    raise PermissionNeeded(permission_help("screen"))


def microphone_state() -> str:
    """allowed | denied | undecided."""
    state = helper_status().get("microphone")
    if state:
        return str(state)
    import ctypes

    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    foundation = library("CoreFoundation")
    library("AVFoundation")
    objc.objc_getClass.restype, objc.objc_getClass.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
    objc.sel_registerName.restype, objc.sel_registerName.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
    foundation.CFStringCreateWithCString.restype = ctypes.c_void_p
    foundation.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    foundation.CFRelease.argtypes = [ctypes.c_void_p]
    device = objc.objc_getClass(b"AVCaptureDevice")
    if not device:
        return "undecided"
    send = ctypes.cast(objc.objc_msgSend, ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p))
    audio = foundation.CFStringCreateWithCString(None, b"soun", _UTF8)
    code = send(device, objc.sel_registerName(b"authorizationStatusForMediaType:"), audio)
    foundation.CFRelease(audio)
    return {3: "allowed", 0: "undecided"}.get(code, "denied")


def ask_for_microphone() -> None:
    """Show the macOS microphone prompt without waiting for the answer."""
    path = helper_path()
    if path is None:
        return
    try:
        process = subprocess.Popen(
            [path, "allow", "microphone"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except OSError:
        return
    threading.Thread(target=process.wait, daemon=True, name="clipz-microphone-prompt").start()


def privacy_section(kind: str) -> str:
    """Where the switch lives in System Settings."""
    if kind == "screen":
        name = "Screen & System Audio Recording" if version() >= (15, 0) else "Screen Recording"
    else:
        name = "Microphone"
    return f"System Settings, Privacy & Security, {name}"


def permission_help(kind: str) -> str:
    """One paragraph that says what is missing and how to fix it."""
    if getattr(sys, "frozen", False):
        who = "Clipz"
    else:
        who = "the app you started Clipz from, for example Terminal"
    missing = "record the screen" if kind == "screen" else "use the microphone"
    return (
        f"macOS does not let Clipz {missing} yet. Open {privacy_section(kind)} and switch on {who}. "
        "If it is on already, switch it off and on again."
    )


def open_privacy_settings(kind: str) -> bool:
    """Open System Settings at the right switch. `kind` is screen or microphone."""
    url = f"x-apple.systempreferences:com.apple.preference.security?{_PRIVACY_PANES[kind]}"
    try:
        return subprocess.run(["open", url], timeout=10.0, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------------------------------
# Small services
# --------------------------------------------------------------------------------------------------


def notify(title: str, body: str) -> None:
    """A notification through AppleScript. The texts travel as arguments, so nothing in them can run as script."""
    script = ["on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run"]
    cmd = ["osascript", *(part for line in script for part in ("-e", line)), title, body]
    try:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5.0, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def screenshot(output: Path, *, display: int = 1, cursor: bool = True) -> None:
    """Save one display as a PNG."""
    require_screen_access()
    cmd = ["screencapture", "-x", *(["-C"] if cursor else []), "-D", str(max(1, display)), "-t", "png", str(output)]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=20.0, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"The screenshot failed: {exc}") from exc
    if result.returncode != 0 or not output.is_file():
        raise RuntimeError(f"The screenshot failed: {result.stderr.strip()[-200:] or 'macOS saved no picture'}")
