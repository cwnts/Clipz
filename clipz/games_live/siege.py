"""Rainbow Six Siege saves a replay after every round, and in it is the kill feed that the player has seen.

A replay (.rec) has a head that is easy to read: who played, who recorded it and how many seconds into the recording
every frame was drawn. The rest is compressed: channels of envelopes, each stamped with its frame. Clipz only looks for
the envelopes that report a kill. Maps, operators and seasons make no difference to that.

The format was worked out by the r6-dissect project (https://github.com/redraskal/r6-dissect, Copyright (c) 2022
Benjamin Ryan, MIT License), its frame table by https://github.com/SorrowXXX/r6-rec-reverse (MIT License).
"""

from __future__ import annotations

import struct
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .base import Source
from .files import install_folder

try:
    from compression import zstd
except ImportError:  # before Python 3.14
    zstd = None  # type: ignore[assignment]

_MAGIC = b"dissect\0"
_VERSION = 8  # of the container, since season Y11S2
_ZSTD = b"\x28\xb5\x2f\xfd"
_CHANNEL_HEAD = 45
_KILL = b"\x59\x34\xe5\x8b\x04"
_KILLER = b"\0\x22\xd9\x13\x3c\xba"  # an empty text, then the field with the killer's name
_IN_A_ROUND = {2: "double", 3: "triple", 4: "quad", 5: "ace"}


class UnknownFormat(ValueError):
    """Not a replay that this version of Clipz understands."""


@dataclass
class Kill:
    at: float  # seconds into the recording
    killer: str  # "" when the target died without another player
    target: str
    headshot: bool


@dataclass
class Round:
    me: str  # whoever recorded it, "" for a spectator
    teams: dict[str, str]  # who played in which of the two teams
    winner: str  # that team, or "" if the game didn't say
    began_at: float  # when the recording began, or 0
    length: float  # of the recording, in seconds
    kills: list[Kill] = field(default_factory=list)


# ------------------------------------------------------------------ the file


class _Head:
    """Reads the first part of a replay, front to back."""

    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def take(self, layout: str) -> tuple:
        values = struct.unpack_from(layout, self.data, self.at)
        self.at += struct.calcsize(layout)
        return values

    def text(self) -> str:
        (size,) = self.take("<Q")
        if size > 1 << 20:
            raise UnknownFormat("a text that is too long")
        (text,) = self.take(f"{size}s")
        return text.decode("utf-8", "replace")


class _Contents:
    """The compressed part of a replay. It is ten times as big when unpacked, so it is only ever read in passing."""

    _PIECE = 1 << 17

    def __init__(self, data: bytes, at: int) -> None:
        self._pieces = self._unpacked(memoryview(data), data, at)
        self._have, self._at = b"", 0

    def _unpacked(self, view: memoryview, data: bytes, at: int) -> Iterator[bytes]:
        while (at := data.find(_ZSTD, at)) >= 0:
            section = zstd.ZstdDecompressor()
            while not section.eof and at < len(data):
                yield section.decompress(view[at : at + self._PIECE])
                at += self._PIECE
            at = min(at, len(data)) - len(section.unused_data)

    def read(self, size: int) -> bytes:
        """The next `size` bytes. Raises EOFError when the replay ends before that."""
        if len(self._have) - self._at < size:
            pieces = [self._have[self._at :]]
            missing = size - len(pieces[0])
            while missing > 0:
                pieces.append(next(self._pieces, b""))
                if not pieces[-1]:
                    raise EOFError
                missing -= len(pieces[-1])
            self._have, self._at = b"".join(pieces), 0
        self._at += size
        return self._have[self._at - size : self._at]


def _envelopes(contents: _Contents) -> Iterator[tuple[int, bytes]]:
    """(frame, what is in it) of every envelope."""
    size, end = struct.unpack("<II", contents.read(8))
    while not end:  # the state at the beginning, in blocks
        contents.read(size)
        size, end = struct.unpack("<II", contents.read(8))
    head = struct.pack("<I", end) + contents.read(_CHANNEL_HEAD - 4)
    while True:
        (count,) = struct.unpack_from("<I", head, 25)
        for _ in range(count - 2):
            frame, size, zero = struct.unpack("<III", contents.read(12))
            if zero or frame > end:
                raise UnknownFormat("an envelope in the wrong place")
            yield frame, contents.read(size)
        try:
            head = contents.read(_CHANNEL_HEAD)
        except EOFError:
            return
        if struct.unpack_from("<I", head)[0] != end:
            raise UnknownFormat("a channel in the wrong place")


def _short_text(data: bytes, at: int) -> tuple[str, int]:
    """A text with its length in one byte in front, and where it ends."""
    end = at + 1 + data[at]
    return data[at + 1 : end].decode("utf-8", "replace"), end


def _kill_at(envelope: bytes, at: int) -> tuple[str, str, bool] | None:
    """(killer, target, headshot) of the report at `at`, if it is one."""
    at += len(_KILL) + 38
    if envelope[at : at + len(_KILLER)] != _KILLER:
        return None
    try:
        killer, at = _short_text(envelope, at + len(_KILLER))
        target, at = _short_text(envelope, at + 15)
    except IndexError:
        return None
    return killer, target, envelope[at + 56 : at + 57] == b"\1"


def read_round(data: bytes) -> Round:
    """What a replay tells about its round. Raises UnknownFormat."""
    if not data.startswith(_MAGIC):
        raise UnknownFormat("not a replay")
    head = _Head(data)
    head.at = len(_MAGIC)
    try:
        (version,) = head.take("<I")
        if version < _VERSION:
            raise UnknownFormat(f"container version {version}")
        head.text()  # the build that wrote it
        first, last, pairs = head.take("<IIQ")
        entries = [(head.text(), head.text()) for _ in range(min(pairs, 4096))]
        _unknown, count = head.take("<QI")
        if count != last - first + 1 or not count:
            raise UnknownFormat("no frame table")
        seconds = [second for _frame, second in struct.iter_unpack("<Id", head.take(f"{count * 12}s")[0])]
        found = _describe(entries, seconds[-1] - seconds[0])
        dead: set[str] = set()
        for frame, envelope in _envelopes(_Contents(data, head.at)):
            at = -1
            while (at := envelope.find(_KILL, at + 1)) >= 0:
                kill = _kill_at(envelope, at)
                # The game repeats its reports, some of them more than a minute later.
                if kill and kill[1] in found.teams and kill[1] not in dead and first <= frame <= last:
                    dead.add(kill[1])
                    found.kills.append(Kill(seconds[frame - first] - seconds[0], *kill))
    except (EOFError, struct.error, zstd.ZstdError) as exc:
        raise UnknownFormat(str(exc) or "it ends too early") from exc
    found.kills.sort(key=lambda kill: kill.at)
    return found


def _describe(entries: list[tuple[str, str]], length: float) -> Round:
    players: list[dict[str, str]] = []
    about: dict[str, str] = {}
    for key, value in entries:
        if key == "playerid":
            players.append({key: value})
        elif key in ("playername", "team") and players:
            players[-1].setdefault(key, value)
        else:
            about[key] = value
    me = next((each.get("playername", "") for each in players if each["playerid"] == about.get("recordingplayerid")), "")
    ahead = [team for team in "01" if _whole(about.get(f"teamscore{team}")) > _whole(about.get(f"startingteamscore{team}"))]
    return Round(
        me=me,
        teams={each["playername"]: each.get("team", "") for each in players if each.get("playername")},
        winner=ahead[0] if len(ahead) == 1 else "",
        began_at=_whole(about.get("starttime")) / 1000,
        length=length,
    )


def _whole(text: str | None) -> int:
    return int(text) if text and text.isdecimal() else 0


# ------------------------------------------------------------------ the plays


def plays_of(found: Round) -> list[tuple[float, str]]:
    """(seconds into the recording, key) of everything the player did in the round, in order."""
    mine = found.teams.get(found.me)
    if mine is None:
        return []
    alive = {team: {name for name, theirs in found.teams.items() if theirs == team} for team in "01"}
    others = "1" if mine == "0" else "0"
    plays: list[tuple[float, str]] = []
    count, alone_since = 0, -1.0
    for kill in found.kills:
        if kill.target == found.me:
            plays.append((kill.at, "death"))
        elif kill.killer == found.me and found.teams[kill.target] == others:
            count += 1
            plays += [(kill.at, "kill")] + ([(kill.at, "headshot")] if kill.headshot else [])
            if count in _IN_A_ROUND:
                plays.append((kill.at, _IN_A_ROUND[count]))
        alive.get(found.teams[kill.target], set()).discard(kill.target)
        if alone_since < 0 and alive.get(mine) == {found.me} and len(alive[others]) >= 2:
            alone_since = kill.at
    if alone_since >= 0 and found.winner == mine:
        decisive = [at for at, key in plays if key == "kill" and at >= alone_since]
        plays.append((decisive[-1] if decisive else found.length, "clutch"))
    return sorted(plays, key=lambda play: play[0])


class Listener(Source):
    _POLL = 2.0
    _LATE = 120.0  # seconds the game may take to write a replay

    def listen(self) -> None:
        if zstd is None:
            self.problem = f"Reading the replays of {self.profile.name} needs Python 3.14 or newer."
            return
        here = [install_folder(self.game, self.profile.steam_ids, inside) for inside in ("MatchReplay", ".")]
        game = here[0] or here[1]  # the game makes the folder when it saves its first replay
        if game is None:
            self.problem = f"Clipz could not find the folder of {self.profile.name}."
            return
        folder = game / "MatchReplay"
        done: set[Path] = set(_replays(folder))
        sizes: dict[Path, int] = {}
        while not self.stopping.wait(self._POLL):
            if not folder.is_dir():
                self.problem = self.profile.setup
            elif self.problem == self.profile.setup:
                self.problem = ""
            for path in _replays(folder):
                if path in done:
                    continue
                try:
                    now = path.stat()
                    if not now.st_size or sizes.get(path) != now.st_size:
                        sizes[path] = now.st_size  # the game is still writing it
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                done.add(path)
                self._tell(data, now.st_mtime)

    def _tell(self, data: bytes, written_at: float) -> None:
        self.heard_at = time.time()
        try:
            found = read_round(data)
        except UnknownFormat:
            self.problem = f"Clipz can't read the replays of this version of {self.profile.name} yet. Look for an update of Clipz."
            return
        self.problem = ""
        # Newer replays say when they began. Otherwise the recording ended when the game wrote the file.
        began = found.began_at if 0 <= written_at - found.began_at - found.length < self._LATE else written_at - found.length
        plays = plays_of(found)
        for number, (at, key) in enumerate(plays, 1):
            self.play(key, at=began + at, final=number == len(plays))


def _replays(folder: Path) -> list[Path]:
    """The rounds of the last two matches. A match has a folder with its date in the name."""
    try:
        matches = sorted(each for each in folder.iterdir() if each.is_dir())[-2:]
        return [path for match in matches for path in sorted(match.glob("*.rec"))]
    except OSError:
        return []
