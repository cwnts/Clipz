"""What every source of plays has in common."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import GameProfile, GameSettings


@dataclass(frozen=True)
class Play:
    """One moment in a game, reported by a source. The engine decides whether it becomes a clip."""

    key: str  # a PlayType.key of the game's profile, or "cue" and "loud"
    at: float  # time.time() at which it happened, which can be minutes ago (Siege reports after the round)
    label: str = ""  # a better name than the PlayType has, such as "OvertimeGoal"
    final: bool = False  # nothing more will follow: a round or match is over, so don't wait for another play


@dataclass(frozen=True)
class RunningGame:
    """The game that is being played right now."""

    name: str  # as canonical_game() spells it
    pid: int = 0
    app_id: str = ""  # on Steam
    folder: Path | None = None  # where it is installed, when that is known
    since: float = field(default_factory=time.time)


class Source(threading.Thread):
    """Listens to one game while it runs. The engine starts it when the game starts and stops it afterwards.

    A subclass implements listen(), which returns when `self.stopping` is set. It must never raise for something
    that can happen on a player's computer: a missing file, a closed port or nonsense in a log is a `problem`.
    """

    def __init__(
        self, profile: GameProfile, settings: GameSettings, game: RunningGame, report: Callable[[Play], None]
    ) -> None:
        super().__init__(daemon=True, name=f"clipz-{profile.source}")
        self.profile, self.settings, self.game = profile, settings, game
        self.report = report
        self.stopping = threading.Event()
        self.heard_at = 0.0  # when the game last said anything
        self.problem = ""  # one sentence that tells the player what to do

    def listen(self) -> None:
        raise NotImplementedError

    def run(self) -> None:
        try:
            self.listen()
        except Exception as exc:  # noqa: BLE001 (one game's odd data must not end the recorder)
            self.problem = f"Clipz could not understand {self.profile.name}: {exc}"

    def play(self, key: str, *, at: float | None = None, label: str = "", final: bool = False) -> None:
        self.report(Play(key, time.time() if at is None else at, label, final))

    def stop(self) -> None:
        self.stopping.set()

    def status(self) -> dict[str, Any]:
        return {"heard_at": self.heard_at, "problem": self.problem}


class Streak:
    """Counts kills that follow each other quickly, for games that only report single ones."""

    KEYS = {2: "double", 3: "triple", 4: "quad"}

    def __init__(self, window: float = 12.0) -> None:
        self.window = window
        self.count = 0
        self._last = 0.0

    def add(self, at: float) -> str:
        """The key of what this kill makes it: "kill", "double", "triple", "quad" or "multi"."""
        self.count = self.count + 1 if at - self._last <= self.window else 1
        self._last = at
        return "kill" if self.count == 1 else self.KEYS.get(self.count, "multi")
