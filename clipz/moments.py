"""Turns the plays of a game into clips: what belongs together, from when to when to save, and what to call it.

Whoever notices something worth a clip reports it as a Play: a listener in games_live, a log, the microphone. Plays that
follow each other closely share one clip, which is named after the best of them.
"""

from __future__ import annotations

import json
import math
import os
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .config import runtime_dir
from .games_live import PROFILES, GameSettings, configured_games, profile_of, settings_for
from .games_live.base import Play

_JOIN = 8.0  # a play this many seconds after the end of a clip still belongs to it
_MULTI_KILL = 12.0  # the listeners take kills that are no further apart than this for one multi-kill
_SETTLE = 1.0  # plays are reported a moment late, several at once, and the recorder needs a moment as well
_SHORTEST_LEAD = 2.0  # rather show less of what led to a play than split it from the next one
_ROOM = 20  # seconds that the plays of one clip can be apart, whatever length the player likes for their own clips

# How many kills it takes.
_KILLS = {"kill": 1, "double": 2, "triple": 3, "quad": 4, "ace": 5, "penta": 5, "multi": 5}
# What no profile lists: a picture that the player looks for, a line in a log that they watch, a loud moment.
_OTHER_RANKS = {"cue": 26, "log": 20, "loud": 1}


# ------------------------------------------------------------------ lengths


def clip_seconds(cfg: dict[str, Any]) -> int:
    """How long the player wants the clips that they save themselves."""
    return max(5, int(cfg.get("recorder", {}).get("replay_seconds", 60)))


def seconds_around(cfg: dict[str, Any], settings: GameSettings) -> tuple[float, float]:
    """How much an automatic clip shows before its first play and after its last one."""
    autoclip = cfg.get("autoclip", {})
    before, after = float(autoclip.get("seconds_before", 12)), float(autoclip.get("post_event_delay_seconds", 4))
    return settings.before or max(0.0, before), settings.after or max(0.0, after)


def buffer_seconds(cfg: dict[str, Any], game: str = "") -> int:
    """What the replay buffer has to hold while `game` is played, or while no game is."""
    settings, profile = settings_for(cfg, game), profile_of(game)
    if not cfg.get("autoclip", {}).get("enabled", True) or not settings.enabled:
        return clip_seconds(cfg)
    listening = profile is not None and profile.here() and settings.catches_anything()
    return max(
        clip_seconds(cfg),
        math.ceil(sum(seconds_around(cfg, settings)) + _JOIN) + _ROOM,
        profile.buffer_seconds if profile and listening else 0,
    )


def longest_buffer(cfg: dict[str, Any]) -> int:
    """The most that the replay buffer may ever have to hold with these settings."""
    return max(buffer_seconds(cfg, game) for game in ("", *(profile.name for profile in PROFILES), *configured_games(cfg)))


# ------------------------------------------------------------------ clips


@dataclass(frozen=True)
class ClipRequest:
    """A clip that the player or a play asks for."""

    trigger: str = "Manual"  # what it is called
    game: str = ""  # "" for the one that is being played
    start: float = 0.0  # time.time(). 0 for as long as the player wants a clip to be
    end: float = 0.0  # 0 for the moment of asking
    asked_at: float = field(default_factory=time.time)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClipRequest:
        known = {each.name: str if each.name in ("trigger", "game") else float for each in fields(cls)}
        return cls(**{name: known[name](value) for name, value in data.items() if name in known})

    def window(self, usual: float) -> tuple[float, float]:
        """From when to when, where `usual` is how long a clip is that says nothing about it."""
        end = self.end or self.asked_at
        return self.start or end - usual, end


class Collector:
    """Gathers the plays of one game into clips."""

    def __init__(self, cfg: dict[str, Any], game: str) -> None:
        self.settings = settings_for(cfg, game)
        self.before, self.after = seconds_around(cfg, self.settings)
        self.reach = float(buffer_seconds(cfg, game))  # how far back the replay buffer goes
        self.busy_until = 0.0  # what happens until then belongs together, because a round is being played
        profile = profile_of(game)
        self._types = {play.key: play for play in profile.plays} if profile else {}
        self._kills: deque[float] = deque(maxlen=max(_KILLS.values()))
        self._finished: list[ClipRequest] = []
        self._start_afresh()

    def _start_afresh(self) -> None:
        self._plays: list[Play] = []
        self._first, self._last = math.inf, -math.inf  # when the plays of the open clip happened
        self._heard_at = 0.0  # when the latest of them was reported
        self._over = False  # nothing more will follow

    def add(self, play: Play, now: float) -> None:
        """Take in a play that has just been reported."""
        if play.key == "kill":
            self._kills.append(play.at)
        if not self.catches(play.key) or play.at < now - self.reach:
            self._over = self._over or play.final
            return
        first = self._beginning(play, now)
        if self._plays and not self._joins(first, play.at, now):
            self._close(now)
        self._plays.append(play)
        self._first, self._last = min(self._first, first), max(self._last, play.at)
        self._heard_at, self._over = now, play.final

    def catches(self, key: str) -> bool:
        """Whether the player wants clips of this. Who wants double kills also gets triple kills, which begin as one."""
        if key in _OTHER_RANKS:
            return self.settings.enabled  # they have switches of their own
        kills = _KILLS.get(key, 0)
        return self.settings.catches(key) or any(self.settings.catches(each) for each, count in _KILLS.items() if count <= kills)

    def due(self, now: float) -> list[ClipRequest]:
        """The clips that are complete and can be saved now."""
        if self._plays and now >= self._closes_at():
            self._close(now)
        finished, self._finished = self._finished, []
        return finished

    def finish(self, now: float) -> list[ClipRequest]:
        """What there is, because the game has ended or the recorder is about to."""
        if self._plays:
            self._close(now)
        self._kills.clear()
        return self.due(now)

    def rank(self, play: Play) -> int:
        return self._types[play.key].rank if play.key in self._types else _OTHER_RANKS.get(play.key, 0)

    def label(self, play: Play) -> str:
        return play.label or (self._types[play.key].label if play.key in self._types else play.key.title())

    # -------------------------------------------------------------- the open clip

    def _beginning(self, play: Play, now: float) -> float:
        """When a play began: a multi-kill with its first kill, unless that is too long ago for one clip."""
        kills = _KILLS.get(play.key, 0)
        chain = sorted(self._kills)[-kills:] if kills > 1 else []
        return min((at for at in chain if at <= play.at and self._fits(at, play.at, now)), default=play.at)

    def _fits(self, first: float, last: float, now: float) -> bool:
        """Whether the replay buffer still has everything from `first` on once `last` can be saved."""
        saved_at = max(now, last + self.after) + _SETTLE
        return saved_at - first + min(self.before, _SHORTEST_LEAD) <= self.reach

    def _joins(self, first: float, last: float, now: float) -> bool:
        quiet = self._patience()
        close = first <= max(self._last + quiet, self.busy_until) and last >= self._first - quiet
        return close and self._fits(min(first, self._first), max(last, self._last), now)

    def _patience(self) -> float:
        """How many seconds after a play the next one still joins it."""
        return max(self.after + _JOIN, _MULTI_KILL)

    def _closes_at(self) -> float:
        ready = max(self._last + self.after, self._heard_at) + _SETTLE
        quiet = ready if self._over else max(self._last + self._patience() + _SETTLE, self.busy_until)
        leaves_the_buffer = self._first - self.before + self.reach - _SETTLE
        return max(ready, min(quiet, leaves_the_buffer))

    def _close(self, now: float) -> None:
        best = max(self._plays, key=lambda play: (self.rank(play), play.at))
        start, end = self._first - self.before, min(self._last + self.after, now)
        self._finished.append(ClipRequest(self.label(best), self.settings.game, start, end, asked_at=now))
        self._start_afresh()


# ------------------------------------------------------------------ what happened when


_REMEMBERED = 12 * 3600.0
_MOST_REMEMBERED = 3000
_JOURNAL_SIZE = 512 * 1024
_SAME_MOMENT = 0.6  # one kill can be a kill, a headshot and a triple kill


def _journal() -> Path:
    folder = runtime_dir()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "plays.jsonl"


def _entries() -> Iterator[tuple[float, str, str, int]]:
    """(when, game, label, rank) of everything that is written down."""
    try:
        lines = _journal().read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            at, game, label, rank = json.loads(line)
            yield float(at), str(game), str(label), int(rank)
        except (TypeError, ValueError):
            continue  # it is just being written


def remember(at: float, game: str, label: str, rank: int) -> None:
    """Write down a play, caught or not, for the timelines of all clips and recordings that show it."""
    journal = _journal()
    try:
        if journal.is_file() and journal.stat().st_size > _JOURNAL_SIZE:
            recent = [json.dumps(entry) + "\n" for entry in _entries() if entry[0] > time.time() - _REMEMBERED]
            shorter = journal.with_name(f".{journal.name}.{os.getpid()}.tmp")
            shorter.write_text("".join(recent[-_MOST_REMEMBERED:]), encoding="utf-8")
            shorter.replace(journal)
        with journal.open("a", encoding="utf-8") as file:
            file.write(json.dumps((round(at, 3), game, label, rank)) + "\n")
    except OSError:
        pass  # a full disk is reported by whoever saves the clip


def marks_between(start: float, end: float, game: str) -> list[tuple[float, str]]:
    """What happened in `game` in that time: how many seconds after `start`, and what. One mark for each moment."""
    found = sorted(entry for entry in _entries() if start <= entry[0] <= end and entry[1] in ("", game))
    moments: list[list[tuple[float, str, str, int]]] = []
    for entry in found:
        if moments and entry[0] - moments[-1][0][0] <= _SAME_MOMENT:
            moments[-1].append(entry)
        else:
            moments.append([entry])
    return [(moment[0][0] - start, max(moment, key=lambda entry: entry[3])[2]) for moment in moments]
