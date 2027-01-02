"""Clipz's own screen recorder for Linux on Wayland: the small `clipz-capture` program, written in Blood.

It takes the pictures from the compositor through PipeWire, turns them into video on the graphics card and sends them
with the sound to ffmpeg as one stream. Its source is in packaging/linux/recorder. On KDE it asks for the screen
directly. Other desktops share it through their portal, which asks the user once and then remembers the answer.
"""

from __future__ import annotations

import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import sysinfo
from .config import cache_dir, recorded_fps
from .dbus_wire import DBusError, DBusMessage, ObjectPath, SessionBus, Variant, sender_token

HELPER = "clipz-capture"
KDE = "own_kde"
PORTAL = "own_portal"
METHODS = (KDE, PORTAL)
NO_SCREEN = 77  # the same meaning as in qt_capture
NOT_CONNECTED = 78  # the chosen screen is not there

_PORTAL = "org.freedesktop.portal.Desktop"
_PORTAL_PATH = "/org/freedesktop/portal/desktop"
_SCREENCAST = "org.freedesktop.portal.ScreenCast"
_ANSWER_WITHIN = 300.0  # the user may take a moment to find the question
_QUALITY = {"medium": 28, "high": 25, "very_high": 22, "ultra": 19}

_ASK_AGAIN = 30.0
_found: dict[str, tuple[float, frozenset[str]]] = {}  # by display: until when it counts, and what was found


def helper_path() -> str | None:
    if not sysinfo.IS_LINUX:
        return None
    root = sysinfo.install_dir()
    for candidate in (root / HELPER, root / "packaging" / "linux" / "recorder" / "build" / HELPER):
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which(HELPER)


def abilities() -> frozenset[str]:
    """What works here: "gl" (the recorder runs at all), "nvenc" (it encodes too) and "kde" (no question appears)."""
    display = os.environ.get("WAYLAND_DISPLAY", "")
    helper = helper_path()
    if not helper or not display:
        return frozenset()
    until, words = _found.get(display, (0.0, frozenset()))
    if time.monotonic() < until:
        return words
    try:
        result = subprocess.run([helper, "--check"], capture_output=True, text=True, timeout=15.0, check=False)
        words = frozenset(result.stdout.split())
    except (OSError, subprocess.SubprocessError):
        words = frozenset()
    if "gl" not in words:
        words = frozenset()
    # Right after the login the desktop may not be ready, so only the best answer is kept for good.
    complete = "kde" in words or (words and "KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "").upper())
    _found[display] = (math.inf if complete else time.monotonic() + _ASK_AGAIN, words)
    return words


def _simple_sound(track: str) -> bool:
    return not track.startswith("app") and "|" not in track


def fits(cfg: dict[str, Any]) -> bool:
    """Whether these settings ask for nothing that only gpu-screen-recorder can do."""
    rec = cfg.get("recorder", {})
    tracks = rec.get("audio_tracks", [])
    return str(rec.get("codec", "h264")) in ("auto", "h264", "hevc") and all(_simple_sound(str(track)) for track in tracks)


def methods(cfg: dict[str, Any]) -> list[str]:
    """How this recorder can see the screen here, if it can."""
    words = abilities()
    if not words or not fits(cfg):
        return []
    wants_portal = str(cfg.get("recorder", {}).get("capture_target", "screen")) == "portal"
    return [KDE] if "kde" in words and not wants_portal else [PORTAL]


def encodes() -> bool:
    return "nvenc" in abilities()


def build_command(cfg: dict[str, Any], method: str) -> list[str]:
    rec = cfg.get("recorder", {})
    eco = str(rec.get("gpu_eco_mode", "auto"))
    mode = str(rec.get("bitrate_mode", "cbr"))
    quality = str(rec.get("quality", "20000")).strip().lower()
    options = ["--fps", str(recorded_fps(rec))]
    if encodes():
        from .ffbuffer import _bitrate_kbps

        options += ["--kbps", str(_bitrate_kbps(quality)), "--effort", {"eco": "1", "quality": "5"}.get(eco, "3")]
        if eco == "eco" or mode in ("auto", "vbr", "qp"):
            options += ["--quality", str(28 if eco == "eco" else _QUALITY.get(quality, 25))]
        if str(rec.get("codec", "h264")) == "hevc":
            options.append("--hevc")
    else:
        options.append("--raw")
    size = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", str(rec.get("resolution", "")))
    if size and int(size[1]) and int(size[2]):
        options += ["--size", f"{size[1]}x{size[2]}"]
    if not rec.get("capture_cursor", True):
        options.append("--no-cursor")
    for track in sounds(cfg):
        options += ["--sound", track.removeprefix("device:")]
    if method == PORTAL:
        from .qt_capture import helper_executable

        keep = ["--remember"] if rec.get("restore_portal_session", True) else []
        return [*helper_executable(), "--portal", *keep, *options]
    target = str(rec.get("capture_target", "screen"))
    if target not in ("", "screen", "focused", "portal"):
        options += ["--screen", target]
    return [helper_path() or HELPER, *options]


def sounds(cfg: dict[str, Any]) -> list[str]:
    return [track for t in cfg.get("recorder", {}).get("audio_tracks", []) if (track := str(t).strip()) and _simple_sound(track)]


def screenshot(cfg: dict[str, Any], picture: Path) -> bool:
    """One picture of the screen, without asking. False where that is not possible."""
    if methods(cfg) != [KDE]:
        return False
    rec = {**cfg.get("recorder", {}), "resolution": "", "audio_tracks": [], "fps": 30}
    options = [word for word in build_command({**cfg, "recorder": rec}, KDE) if word != "--raw"]
    shot = subprocess.Popen([*options, "--raw"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "matroska", "-i", "pipe:0", "-frames:v", "1", str(picture)],
            stdin=shot.stdout, capture_output=True, timeout=10.0, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        shot.kill()
        shot.communicate()
    return picture.is_file()


# ------------------------------------------------------------------ the portal


class _Refused(RuntimeError):
    pass


class _Portal:
    """Asks the desktop's portal for a screen. The screen stays shared as long as the connection is open."""

    def __init__(self) -> None:
        self.bus = SessionBus()
        self._answers: dict[str, tuple[int, dict[str, Any]]] = {}
        self._news = threading.Condition()
        rule = f"type='signal',sender='{_PORTAL}',interface='org.freedesktop.portal.Request',member='Response'"
        self.bus.add_signal_handler(self._hear, rule)

    def _hear(self, message: DBusMessage) -> None:
        if message.member == "Response" and len(message.args) == 2:
            with self._news:
                self._answers[message.path] = (int(message.args[0]), message.args[1])
                self._news.notify_all()

    def _ask(self, member: str, signature: str, args: list[Any], options: dict[str, Any], within: float) -> dict[str, Any]:
        token = f"clipz_{secrets.token_hex(8)}"
        options = {**options, "handle_token": Variant("s", token)}
        reply = self.bus.call(_PORTAL, _PORTAL_PATH, _SCREENCAST, member, signature, [*args, options], timeout=30.0)
        paths = {f"{_PORTAL_PATH}/request/{sender_token(self.bus.unique_name)}/{token}", str(reply[0])}
        until = time.monotonic() + within
        with self._news:
            while not (known := paths & self._answers.keys()):
                left = until - time.monotonic()
                if left <= 0 or self.bus.closed:
                    raise _Refused(f"{member} got no answer")
                self._news.wait(min(left, 1.0))
            code, result = self._answers.pop(known.pop())
        if code:
            raise _Refused(f"{member} was refused")
        return result

    def _property(self, name: str) -> int:
        try:
            reply = self.bus.call(_PORTAL, _PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get", "ss", [_SCREENCAST, name])
            return int(reply[0])
        except (DBusError, TypeError, ValueError, IndexError):
            return 0

    def share(self, *, cursor: bool, remembered: str, remember: bool) -> tuple[int, str]:
        """(PipeWire node, what to remember for the next time so that no question appears)."""
        session_token = {"session_handle_token": Variant("s", f"clipz_{secrets.token_hex(8)}")}
        session = ObjectPath(self._ask("CreateSession", "a{sv}", [], session_token, 30.0)["session_handle"])
        wishes: dict[str, Any] = {"types": Variant("u", 1), "multiple": Variant("b", False)}
        mode = 2 if cursor else 1
        if self._property("AvailableCursorModes") & mode:
            wishes["cursor_mode"] = Variant("u", mode)
        if remember and self._property("version") >= 4:
            wishes["persist_mode"] = Variant("u", 2)
            if remembered:
                wishes["restore_token"] = Variant("s", remembered)
        self._ask("SelectSources", "oa{sv}", [session], wishes, 30.0)
        result = self._ask("Start", "osa{sv}", [session, ""], {}, _ANSWER_WITHIN)
        streams = result.get("streams") or []
        if not streams:
            raise _Refused("no screen was chosen")
        return int(streams[0][0]), str(result.get("restore_token", ""))


def run_portal_helper(argv: list[str]) -> int:
    """Shares a screen through the portal, then becomes `clipz-capture`, which inherits the connection."""
    remember = "--remember" in argv
    options = [word for word in argv if word not in ("--remember", "--portal", "--capture-helper")]
    helper = helper_path()
    if helper is None:
        return 1
    memory = cache_dir() / "shared-screen"
    try:
        remembered = memory.read_text(encoding="utf-8").strip()
    except OSError:
        remembered = ""
    try:
        portal = _Portal()
        # shortcut: reads the node from the normal PipeWire connection, switch to OpenPipeWireRemote for a sandboxed Clipz.
        node, token = portal.share(cursor="--no-cursor" not in options, remembered=remembered, remember=remember)
    except _Refused as exc:
        sys.stderr.write(f"{HELPER}: {exc}\n")
        return NO_SCREEN
    except (DBusError, OSError, KeyError, TypeError, ValueError) as exc:
        sys.stderr.write(f"{HELPER}: the desktop cannot share its screen ({exc})\n")
        return 1
    if remember and token:
        memory.parent.mkdir(parents=True, exist_ok=True)
        memory.touch(0o600)
        memory.write_text(token, encoding="utf-8")
    os.set_inheritable(portal.bus.fileno(), True)
    os.execv(helper, [helper, "--node", str(node), *options])
