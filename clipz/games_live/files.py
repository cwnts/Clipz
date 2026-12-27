"""Who plays on this computer, where games keep their files, and how to follow a log while a game writes it."""

from __future__ import annotations

import os
import re
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .. import sysinfo
from ..detector import SteamApp, steam_apps, steam_root_candidates
from .base import RunningGame

_MOST_AT_ONCE = 4 << 20  # bytes of a log per look, far more than a game writes in between
_SHELL_FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
_SHELL_NAMES = {"Documents": "Personal", "Saved Games": "{4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4}"}


# ------------------------------------------------------------------ people


@dataclass(frozen=True)
class SteamAccount:
    steam_id: str
    name: str  # as other players see it


def steam_accounts() -> list[SteamAccount]:
    """Everybody who has signed in to Steam on this computer, the latest first."""
    found: dict[str, tuple[tuple[bool, int], SteamAccount]] = {}
    for root in steam_root_candidates():
        try:
            text = (root / "config" / "loginusers.vdf").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for steam_id, body in re.findall(r'"(\d{17})"\s*\{(.*?)\n\s*\}', text, re.DOTALL):
            values = {key.lower(): value for key, value in re.findall(r'"(\w+)"[ \t]+"((?:[^"\\]|\\.)*)"', body)}
            stamp = values.get("timestamp", "")
            latest = values.get("mostrecent") == "1", int(stamp) if stamp.isdigit() else 0
            found[steam_id] = latest, SteamAccount(steam_id, re.sub(r"\\(.)", r"\1", values.get("personaname", "")))
    return [account for _latest, account in sorted(found.values(), key=lambda each: each[0], reverse=True)]


def player_names(chosen: str) -> list[str]:
    """What the player may be called in a game that uses Steam names: their own word for it, or their Steam name."""
    return [chosen] if chosen else [account.name for account in steam_accounts()[:1] if account.name]


# ------------------------------------------------------------------ folders


def install_folder(game: RunningGame, steam_ids: Iterable[str], inside: str) -> Path | None:
    """The folder of an installed game, which is the one that has `inside` in it."""
    program = sysinfo.process_image_path(game.pid) if game.pid else ""
    starts = [game.folder] if game.folder else []
    starts += [Path(program).parent] if program else []
    wanted = {game.app_id, *steam_ids} - {""}
    for start in (*starts, *(app.path for app in _steam_games(wanted))):
        for folder in (start, *list(start.parents)[:4]):  # a program is often a few folders down, as in Binaries/Win64
            if _exists(folder / inside):
                return folder
    return None


def user_folders(name: str, steam_ids: Iterable[str], pid: int = 0) -> list[Path]:
    """Folders such as "Documents" as a Windows game sees them: the player's own, or on Linux those of Wine or Proton."""
    if not sysinfo.IS_LINUX:
        return _own_folders(name)
    found: dict[Path, None] = {}
    for prefix in _wine_prefixes(set(steam_ids), pid):
        try:
            users = sorted((prefix / "drive_c" / "users").iterdir())
        except OSError:
            continue
        for user in users:
            folder = user / name
            if user.name != "Public" and _exists(folder):
                found[folder.resolve()] = None
    return list(found)


def _own_folders(name: str) -> list[Path]:
    """The folder where it normally is, and where the player has moved it to."""
    found = [Path.home() / name]
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SHELL_FOLDERS) as key:
                moved = Path(os.path.expandvars(str(winreg.QueryValueEx(key, _SHELL_NAMES[name])[0])))
        except (KeyError, OSError):
            return found
        if moved not in found:
            found.insert(0, moved)
    return found


def _wine_prefixes(steam_ids: set[str], pid: int) -> Iterator[Path]:
    """Where Wine or Proton keeps the C: drive of a game. The game itself knows best, Steam keeps one for each game."""
    try:
        environment = Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", "replace") if pid else ""
    except OSError:
        environment = ""
    for entry in environment.split("\0"):
        name, _, value = entry.partition("=")
        if value and name in ("WINEPREFIX", "STEAM_COMPAT_DATA_PATH"):
            yield Path(value) if name == "WINEPREFIX" else Path(value) / "pfx"
    for app in _steam_games(steam_ids):
        yield app.library / "compatdata" / app.app_id / "pfx"


def _steam_games(steam_ids: set[str]) -> list[SteamApp]:
    return [app for app in steam_apps() if app.app_id in steam_ids] if steam_ids else []


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


# ------------------------------------------------------------------ logs


class LogFile:
    """Reads what a game adds to a text file. It is open only for a moment, so that the game can still replace it."""

    def __init__(self, path: Path, *, from_start: bool = False) -> None:
        """What the file already contains counts as old unless `from_start`. A file that appears later is all new."""
        self.path = path
        self._at = 0 if from_start else -1
        self._file_id = 0

    def new_lines(self) -> list[str]:
        """The lines since the last call. One that the game is still writing waits for the next call."""
        try:
            now = self.path.stat()
            if self._at < 0:
                self._at, self._file_id = now.st_size, now.st_ino
            elif self._file_id not in (0, now.st_ino) or now.st_size < self._at:
                self._at = 0  # the game has started a new file with the same name
            self._file_id = now.st_ino
            if now.st_size == self._at:
                return []
            with self.path.open("rb") as file:
                file.seek(self._at)
                data = file.read(_MOST_AT_ONCE)
        except FileNotFoundError:
            self._at, self._file_id = 0, 0
            return []
        except OSError:  # locked for a moment
            return []
        end = data.rfind(b"\n") + 1
        if not end and len(data) == _MOST_AT_ONCE:
            end = len(data)
        self._at += end
        return [line.rstrip("\r") for line in data[:end].decode("utf-8", "replace").split("\n")[:-1]] if end else []


class LogFamily:
    """Follows the newest of several logs, for games that start another file every time or are installed more than once."""

    _LOOK_AGAIN = 3.0

    def __init__(self, folders: Iterable[Path], pattern: str) -> None:
        self._folders, self._pattern = list(folders), pattern
        self._known: dict[Path, LogFile] = {}
        self._current: LogFile | None = None
        for path in _by_age(self._folders, self._pattern):
            self._known[path] = LogFile(path)
            self._known[path].new_lines()  # remembers where it ends
        self._look_at = 0.0

    @property
    def path(self) -> Path | None:
        """The file that is being followed."""
        return self._current.path if self._current else None

    def new_lines(self) -> list[str]:
        lines = self._current.new_lines() if self._current else []
        if time.monotonic() >= self._look_at:
            self._look_at = time.monotonic() + self._LOOK_AGAIN
            found = _by_age(self._folders, self._pattern)
            if found and found[-1] != self.path:
                self._current = self._known.setdefault(found[-1], LogFile(found[-1], from_start=True))
                lines += self._current.new_lines()
        return lines


def _by_age(folders: Iterable[Path], pattern: str) -> list[Path]:
    """The files that match `pattern` in `folders`, the one that was written to last at the end."""
    found: list[tuple[float, Path]] = []
    for folder in folders:
        try:
            found += [(path.stat().st_mtime, path) for path in folder.glob(pattern)]
        except OSError:
            continue
    return [path for _when, path in sorted(found)]


def written_lately(path: Path) -> bool:
    """Whether a game that runs right now can have written to this file."""
    try:
        return time.time() - path.stat().st_mtime < 3600
    except OSError:
        return False
