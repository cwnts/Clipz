"""Rocket League tells programs on the same computer about goals and saves, through its official Stats API.

The API is off until the player's settings ask for it, see install(). While a match runs, the game then sends one JSON
message after another to everybody who connects to its local port. https://www.rocketleague.com/en/developer/stats-api
"""

from __future__ import annotations

import base64
import codecs
import json
import os
import re
import socket
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .base import Source
from .files import install_folder, steam_accounts, user_folders

_STEAM_ID = "252950"
_PORT, _WEB_PORT = 49123, 49124
_RATE = 2  # reports per second of who is where. Goals and saves are sent at once, whatever this is.

_CONFIG = Path("TAGame", "Config")
_SECTION = re.compile(r"^[ \t]*\[TAGame\.MatchStatsExporter_TA\][^\r\n]*", re.IGNORECASE | re.MULTILINE)
_NEXT_SECTION = re.compile(r"^[ \t]*\[", re.MULTILINE)
_MESSAGE_START = re.compile(r'\{\s*"event"\s*:', re.IGNORECASE)

_STATS = {"hattrick": "hattrick", "epicsave": "epic_save", "save": "save", "assist": "assist", "demolish": "demo"}
_RESTART = "Restart Rocket League once. After that it reports your goals and saves to Clipz."


# ------------------------------------------------------------------ the game's settings


def install(folder: Path, pid: int = 0) -> Path:
    """Turn on the Stats API of the Rocket League in `folder` and return its settings file. Raises OSError.

    Nothing else in the file changes, and a rate that somebody has already chosen stays. The game reads it at start.
    """
    files = _settings_files(folder, pid)
    for path in files:
        text, encoding = _read(path)
        changed = _turned_on(text)
        if changed != text:
            path.write_bytes(changed.encode(encoding))
    return files[0]


def installed(folder: Path, pid: int = 0) -> bool:
    """Whether the game in `folder` is set to report what happens."""
    try:
        return all(_turned_on(text) == text for text, _encoding in map(_read, _settings_files(folder, pid)))
    except OSError:
        return False


def _settings_files(folder: Path, pid: int = 0) -> list[Path]:
    """The game's own file, and the player's copy of it in Documents, which not everybody has."""
    own = folder / _CONFIG / "TAStatsAPI.ini"
    main = own if own.is_file() else folder / _CONFIG / "DefaultStatsAPI.ini"
    copies = [
        documents / "My Games" / "Rocket League" / _CONFIG / "TAStatsAPI.ini"
        for documents in user_folders("Documents", (_STEAM_ID,), pid)
    ]
    return [main, *(copy for copy in copies if copy.is_file())]


def _read(path: Path) -> tuple[str, str]:
    """The text of a settings file and its encoding, because Unreal games also write UTF-16."""
    data = path.read_bytes()
    encoding = "utf-16" if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE) else "utf-8"
    try:
        return data.decode(encoding), encoding
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def _section(text: str) -> tuple[int, int] | None:
    """Where the lines of the Stats API begin and end in a settings file."""
    head = _SECTION.search(text)
    if head is None:
        return None
    following = _NEXT_SECTION.search(text, head.end())
    return head.end(), following.start() if following else len(text)


def _value(text: str, key: str) -> re.Match[str] | None:
    span = _section(text)
    return re.compile(rf"^[ \t]*{key}[ \t]*=[ \t]*([^\s;]*)", re.IGNORECASE | re.MULTILINE).search(text, *span) if span else None


def _number(text: str, key: str, otherwise: float) -> float:
    found = _value(text, key)
    try:
        return float(found.group(1)) if found else otherwise
    except ValueError:
        return otherwise


def _turned_on(text: str) -> str:
    """The settings with a report rate above 0, and otherwise as they were."""
    if _number(text, "PacketSendRate", 0.0) > 0:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    found, span = _value(text, "PacketSendRate"), _section(text)
    if found:
        return text[: found.start(1)] + str(_RATE) + text[found.end(1) :]
    if span:
        return text[: span[0]] + f"{newline}PacketSendRate={_RATE}" + text[span[0] :]
    gap = "" if not text or text.endswith("\n") else newline
    return f"{text}{gap}[TAGame.MatchStatsExporter_TA]{newline}PacketSendRate={_RATE}{newline}"


# ------------------------------------------------------------------ what the game says


class _Messages:
    """Cuts the stream into messages. They follow each other with or without line breaks, and arrive in any pieces."""

    _TOO_LONG = 4 << 20

    def __init__(self) -> None:
        self._text = ""
        self._decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        self._parse = json.JSONDecoder().raw_decode

    def feed(self, data: bytes) -> Iterator[tuple[str, dict[str, Any]]]:
        """(event, data) of every message that is complete now."""
        self._text += self._decode(data)
        at = self._text.find("{")
        while at >= 0:
            try:
                message, end = self._parse(self._text, at)
            except ValueError:
                following = _MESSAGE_START.search(self._text, at + 1)
                if following is None:
                    break  # the rest of it is still on its way
                at = following.start()
                continue
            at = self._text.find("{", end)
            if isinstance(message, dict):
                yield str(message.get("Event") or message.get("event") or ""), _data_of(message)
        self._text = self._text[at:] if 0 <= at and len(self._text) - at < self._TOO_LONG else ""


def _data_of(message: dict[str, Any]) -> dict[str, Any]:
    """Its contents, which some versions of the game send as JSON inside a string."""
    data = message.get("Data", message.get("data"))
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return {}
    return data if isinstance(data, dict) else {}


class _Me:
    """Works out which player sits at this computer, because no message says so."""

    def __init__(self, steam_ids: Iterable[str], name: str) -> None:
        self._ids, self._wanted = set(steam_ids), name.casefold()
        self._watched: Counter[str] = Counter()  # whose car the camera has followed
        self.forget()

    def forget(self) -> None:
        """The match is over, and in training there is nobody to be told apart from: goals there are not worth a clip."""
        self.name, self.team = "", None

    def look(self, state: dict[str, Any], replay: bool) -> None:
        players = [each for each in state.get("Players") or [] if isinstance(each, dict) and each.get("Name")]
        if len(players) < 2:
            return
        me = self._by_id(players) or self._by_name(players, self._wanted) or self._by_camera(players, state, replay)
        self.name, self.team = (str(me["Name"]), me.get("TeamNum")) if me else ("", None)

    def _by_id(self, players: list[dict[str, Any]]) -> dict[str, Any] | None:
        mine = [each for each in players if self._ids.intersection(str(each.get("PrimaryId")).split("|"))]
        return min(mine, key=lambda each: str(each["PrimaryId"])) if mine else None  # "Steam|…|1" shares the screen

    @staticmethod
    def _by_name(players: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
        return next((each for each in players if name and str(each["Name"]).casefold() == name), None)

    def _by_camera(self, players: list[dict[str, Any]], state: dict[str, Any], replay: bool) -> dict[str, Any] | None:
        """The camera follows your own car, except in replays. Only spectators see the boost of both teams."""
        game = state.get("Game")
        target = game.get("Target") if isinstance(game, dict) else None
        if len({each.get("TeamNum") for each in players if "Boost" in each}) > 1:
            return None
        if not replay and isinstance(target, dict) and target.get("Name"):
            self._watched[str(target["Name"])] += 1
        for name, _times in self._watched.most_common():
            if found := self._by_name(players, name.casefold()):
                return found
        return None

    def is_(self, player: Any) -> bool:
        return isinstance(player, dict) and bool(self.name) and player.get("Name") == self.name


class Listener(Source):
    _TRY_AGAIN = 3.0
    _SILENCE = 60.0  # after that another way to connect may work better
    _PATIENCE = 120.0  # the game opens its port while it starts

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._me = _Me((account.steam_id for account in steam_accounts()), self.settings.player_name)
        self._reached = False  # whether the game has ever let us connect
        self._replay = False  # it shows a goal again, or an old match
        self._old_match = False
        self._reported: dict[str, float] = {}

    def listen(self) -> None:
        ways, started, turn = self._ways(), time.monotonic(), 0
        while not self.stopping.is_set():
            if not self._follow(*ways[turn % len(ways)]):
                turn += 1
            if not (self._reached or self.problem) and time.monotonic() - started > self._PATIENCE:
                self.problem = _RESTART
            self.stopping.wait(self._TRY_AGAIN)

    def _ways(self) -> list[tuple[int, bool]]:
        """(port, whether it is a WebSocket) of everything worth trying. Turns the API on when it was off."""
        ports, web_ports = [], []
        folder = install_folder(self.game, self.profile.steam_ids or (_STEAM_ID,), str(_CONFIG))
        if folder is not None:
            try:
                if not installed(folder, self.game.pid):
                    install(folder, self.game.pid)
                    self.problem = _RESTART
                for text, _encoding in map(_read, reversed(_settings_files(folder, self.game.pid))):
                    ports.append(int(_number(text, "Port", _PORT)))
                    web_ports.append(int(_number(text, "WebPort", _WEB_PORT)))
            except OSError as exc:
                self.problem = f"Clipz is not allowed to turn on the Stats API. Set PacketSendRate={_RATE} in {exc.filename or folder}"
        ports, web_ports = ports or [_PORT], web_ports or [_WEB_PORT]
        ways = [*((port, False) for port in ports), *((port, True) for port in (*web_ports, *ports))]
        return [way for way in dict.fromkeys(ways) if 0 < way[0] < 65536]

    def _follow(self, port: int, web: bool) -> bool:
        """Listen until the connection ends. False when another way should be tried."""
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as line:
                line.settimeout(1.0)
                self._reached = True
                pieces = _web_pieces(line) if web else _pieces(line)
                return self._hear_all(pieces)
        except OSError:
            return bool(self.heard_at)

    def _hear_all(self, pieces: Iterator[bytes]) -> bool:
        messages, started, heard = _Messages(), time.monotonic(), bool(self.heard_at)
        for piece in pieces:
            if self.stopping.is_set():
                break
            for event, data in messages.feed(piece):
                heard = True
                self.heard_at, self.problem = time.time(), ""
                self._hear(event, data)
            if not heard and time.monotonic() - started > self._SILENCE:
                break
        return heard

    def _hear(self, event: str, data: dict[str, Any]) -> None:
        if event == "UpdateState":
            game = data.get("Game")
            self._replay = isinstance(game, dict) and bool(game.get("bReplay"))
            self._old_match = self._old_match and self._replay
            self._me.look(data, self._replay)
        elif event in ("GoalReplayStart", "ReplayCreated"):
            self._replay, self._old_match = True, self._old_match or event == "ReplayCreated"
        elif event in ("GoalReplayEnd", "CountdownBegin", "RoundStarted"):
            self._replay = False
        elif event in ("MatchCreated", "MatchDestroyed"):
            self._me.forget()
            if event == "MatchDestroyed":
                self._replay = self._old_match = False
        elif event == "MatchEnded":
            if self._me.team is not None and data.get("WinnerTeamNum") == self._me.team:
                self._win()
        elif event == "GoalScored":
            if self._me.is_(data.get("Scorer")):
                self._goal()
        elif event == "StatfeedEvent" and self._me.is_(data.get("MainTarget")):
            self._stat(str(data.get("EventName") or ""))

    def _stat(self, name: str) -> None:
        what = name.lower()
        if what == "win":
            self._win()
        elif what == "goal":
            self._goal()
        elif self._replay:
            return
        elif what in _STATS:
            self.play(_STATS[what])
        elif what == "poolshot" or (what.endswith("goal") and what != "owngoal"):
            self.play("special_goal", label=name)

    def _win(self) -> None:
        if not self._old_match:
            self._once("win", 60.0, final=True)

    def _goal(self) -> None:
        if not self._replay:  # the game reports a goal again while it shows it again
            self._once("goal", 3.0)

    def _once(self, key: str, within: float, *, final: bool = False) -> None:
        """Report something that the game tells in two ways, as two different events."""
        now = time.time()
        if now - self._reported.get(key, 0.0) >= within:
            self._reported[key] = now
            self.play(key, at=now, final=final)


# ------------------------------------------------------------------ the connection


def _pieces(line: socket.socket) -> Iterator[bytes]:
    """Whatever arrives, and b"" once a second while nothing does, until the game closes the connection."""
    while True:
        try:
            piece = line.recv(65536)
        except TimeoutError:
            yield b""
            continue
        if not piece:
            return
        yield piece


def _web_pieces(line: socket.socket) -> Iterator[bytes]:
    """The same out of a WebSocket, which wants to be greeted first and packs its messages into frames."""
    key = base64.b64encode(os.urandom(16)).decode()
    line.sendall(
        f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{line.getpeername()[1]}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
    )
    waiting, greeted = b"", False
    for piece in _pieces(line):
        waiting += piece
        if not greeted and waiting.startswith(b"{"):  # no WebSocket after all
            yield waiting
            yield from _pieces(line)
            return
        if not greeted:
            head, end, rest = waiting.partition(b"\r\n\r\n")
            if end:
                if b" 101 " not in head.split(b"\r\n")[0]:
                    return
                waiting, greeted = rest, True
        while greeted and (frame := _web_frame(waiting)):
            kind, contents, size = frame
            waiting = waiting[size:]
            if kind == 8:  # the game says goodbye
                return
            if kind == 9:  # it asks whether we are still there
                line.sendall(bytes((0x8A, 0x80 | len(contents), 0, 0, 0, 0)) + contents)
            else:
                yield contents
        yield b""


def _web_frame(data: bytes) -> tuple[int, bytes, int] | None:
    """(kind, contents, length with its head) of the first frame, or None until all of it is there."""
    if len(data) < 2:
        return None
    size, at = data[1] & 0x7F, 2
    if size > 125:
        width = 2 if size == 126 else 8
        size, at = int.from_bytes(data[2 : 2 + width], "big"), 2 + width
    if len(data) < at + size:
        return None
    return data[0] & 0x0F, data[at : at + size], at + size
