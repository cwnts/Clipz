"""What is being played, since when, and what was saved in this sitting. Nothing in here touches Qt."""

from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import catalog
from ..games import canonical_game

Clip = dict[str, Any]

_GAME_DATA_MAX_AGE = 75.0  # Valve games report in at least every 30 seconds while they run
_VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".flv", ".mov", ".ts"}
_FILE_TIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})")


@dataclass(frozen=True)
class Playing:
    """The running game. `game` is '' when there is none, `since` is 0 when its start is not known."""

    game: str = ""
    since: float = 0.0


# ------------------------------------------------------------------ which game


def game_in(status: dict[str, Any] | None, now: float | None = None) -> str:
    """The running game going by the background recorder's status, or ''."""
    if not status or status.get("stale"):
        return ""
    named = str((status.get("recorder") or {}).get("game") or "")
    if named:
        return canonical_game(named)
    data = (status.get("autoclip") or {}).get("gsi") or {}
    age = (time.time() if now is None else now) - float(data.get("last_payload_at") or 0.0)
    return canonical_game(str(data.get("last_game") or "")) if age < _GAME_DATA_MAX_AGE else ""


def look(cfg: dict[str, Any], front_pid: int = 0) -> Playing:
    """Ask the system what is running. It takes a few milliseconds, so the overlay does this on a thread.

    `front_pid` is the process that had the focus when the overlay was called, where that is known.
    """
    from ..detector import detect_active_context

    context = detect_active_context(cfg)
    if not context.is_game or not context.game_name:
        return Playing()
    since = _steam_game_started_at(context.steam_app_id) if context.steam_app_id else 0.0
    return Playing(canonical_game(context.game_name), since or process_started_at(front_pid))


def process_started_at(pid: int) -> float:
    """When a process was started, in epoch seconds, or 0."""
    if pid <= 0:
        return 0.0
    try:
        if sys.platform == "win32":
            return _windows_started_at(pid)
        if sys.platform == "darwin":
            told = subprocess.run(
                ["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=2, check=False
            )
            return time.time() - parse_elapsed(told.stdout) if told.stdout.strip() else 0.0
        return _linux_started_at(Path("/proc") / str(pid), _boot_time())
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0.0


def parse_elapsed(text: str) -> float:
    """"02:14", "1:02:14" or "3-01:02:14", as `ps` writes it, in seconds."""
    days, _dash, rest = text.strip().rpartition("-")
    seconds = 0
    for part in rest.split(":"):
        seconds = seconds * 60 + int(part)
    return float(int(days or 0) * 86400 + seconds)


def _boot_time() -> float:
    for line in Path("/proc/stat").read_text(encoding="ascii", errors="replace").splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    raise ValueError("no boot time")


def _linux_started_at(process: Path, booted: float) -> float:
    # The name in brackets may contain anything, so count the fields from behind it: number 22 is the start time.
    fields = (process / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
    return booted + int(fields[19]) / os.sysconf("SC_CLK_TCK")


def _steam_game_started_at(app_id: str, root: Path = Path("/proc")) -> float:
    """Steam marks every process of a game with its id; the oldest one is the moment Play was pressed."""
    if not sys.platform.startswith("linux"):
        return 0.0
    mark = f"SteamAppId={app_id}".encode()
    starts: list[float] = []
    try:
        booted = _boot_time()
        for entry in root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if mark in (entry / "environ").read_bytes().split(b"\0"):
                    starts.append(_linux_started_at(entry, booted))
            except (OSError, ValueError, IndexError):
                continue
    except (OSError, ValueError):
        return 0.0
    return min(starts, default=0.0)


def _windows_started_at(pid: int) -> float:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    process = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return 0.0
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(process, *[ctypes.byref(each) for each in times]):
            return 0.0
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return created / 1e7 - 11644473600.0  # 100 ns steps since 1601
    finally:
        kernel32.CloseHandle(process)


# ------------------------------------------------------------------ is a recording running


def recording_since(status: dict[str, Any] | None, now: float | None = None) -> float | None:
    """When the running full recording was started, or None while there is none.

    gpu-screen-recorder doesn't say whether it is recording, but the file it is writing gives it away.
    """
    recorder = (status or {}).get("recorder") or {}
    now = time.time() if now is None else now
    if recorder.get("recording_since"):
        return float(recorder["recording_since"])
    if recorder.get("recording") is True:
        return now
    pid = recorder.get("pid")
    if not pid or not sys.platform.startswith("linux"):
        return None
    return _open_recording(Path(f"/proc/{pid}/fd"), now)


def _open_recording(folder: Path, now: float) -> float | None:
    try:
        links = list(folder.iterdir())
    except OSError:
        return None
    for link in links:
        try:
            target = Path(os.readlink(link))
        except OSError:
            continue
        # "Replay_…" files are clips on their way to the disk; anything else it writes is a recording.
        if target.suffix.lower() not in _VIDEO_SUFFIXES or target.name.startswith("Replay_"):
            continue
        stamp = _FILE_TIME_RE.search(target.name)
        if stamp:
            try:
                return dt.datetime.strptime(stamp.group(1), "%Y-%m-%d_%H-%M-%S").timestamp()
            except ValueError:
                pass
        return now
    return None


# ------------------------------------------------------------------ this sitting


@dataclass
class Sitting:
    """One evening with a game: what the overlay's title, its line of moments and its clips are about."""

    game: str
    live: bool  # the game is running right now
    start: float
    end: float  # the present while it is live
    since: float = 0.0  # when the running game was started, 0 if not known
    clips: list[Clip] = field(default_factory=list)  # oldest first
    bookmarks: list[dict[str, Any]] = field(default_factory=list)  # oldest first


def moment_of(clip: Clip) -> tuple[float, float]:
    """The stretch of time a clip shows. It is stamped when it was saved, which is where it ends."""
    end = float(clip.get("created_at") or 0.0)
    return end - max(0.0, float(clip.get("duration_sec") or 0.0)), end


def sitting(
    library: catalog.Library | None, bookmarks: list[dict[str, Any]], playing: Playing, now: float
) -> Sitting | None:
    """The sitting to show: the one going on, or the last one when nothing is running."""
    originals = [clip for clip in (library.clips if library else []) if not catalog.edit_label(clip)]
    if playing.game:
        since = min(playing.since or now, now)
        own = [clip for clip in originals if catalog.game_of(clip) == playing.game]
        latest = next(iter(catalog.sessions(own)), None)
        clips: dict[int, Clip] = {}
        # A game that was closed and started again belongs to the same evening.
        if latest is not None and since - latest.end.timestamp() <= catalog.SESSION_GAP_SECONDS:
            clips = {int(clip["id"]): clip for clip in latest.clips}
        if playing.since:  # whatever was saved while it runs, even if the game was not recognised at that moment
            clips.update({int(c["id"]): c for c in originals if float(c.get("created_at") or 0.0) >= since})
        found = sorted(clips.values(), key=lambda clip: float(clip.get("created_at") or 0.0))
        start = min([since, *(moment_of(clip)[0] for clip in found)])
        marks = _between(bookmarks, start, now)
        return Sitting(playing.game, True, start, now, playing.since, found, marks)
    if not originals:
        return None
    game = catalog.game_of(originals[0])
    last = catalog.sessions([clip for clip in originals if catalog.game_of(clip) == game])[0]
    start, end = moment_of(last.clips[0])[0], moment_of(last.clips[-1])[1]
    return Sitting(game, False, start, end, 0.0, list(last.clips), _between(bookmarks, start - 60, end + 60))


def _between(bookmarks: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    inside = [mark for mark in bookmarks if start <= float(mark.get("created_at") or 0.0) <= end]
    return sorted(inside, key=lambda mark: float(mark.get("created_at") or 0.0))


# ------------------------------------------------------------------ words


def span_text(seconds: float) -> str:
    """"1h 12m" or "12m"."""
    minutes = int(max(0.0, seconds) // 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m"


def counted(number: int, what: str) -> str:
    return f"{number} {what}{'' if number == 1 else 's'}"


def facts(found: Sitting, now: float) -> list[str]:
    """The short line under the title."""
    words: list[str] = []
    if found.live:
        played = now - found.start  # the whole evening, like the line of moments, even if the game was restarted
        words.append(f"{span_text(played)} so far" if played >= 60 else "Just started")
    else:
        started = dt.datetime.fromtimestamp(found.start)
        day = catalog.day_label(started)
        day = day.lower() if day in {"Today", "Yesterday"} else day
        words.append(f"Last session {day} at {catalog.clock(started)}")
    if found.clips:
        words.append(counted(len(found.clips), "clip"))
    if found.bookmarks:
        words.append(counted(len(found.bookmarks), "bookmark"))
    return words
