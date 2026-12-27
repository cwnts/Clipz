"""World of Warcraft writes a combat log when the player asks for it with /combatlog.

A line is the local time, two spaces and an event with its values: 12/26/2026 21:03:35.123  ENCOUNTER_END,2902,"…",16,20,1,253489
The game writes in blocks, so a line can arrive a good while after what it tells.
"""

from __future__ import annotations

import csv
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .base import Source
from .files import LogFamily, install_folder

_LINE = re.compile(r"(\d+)/(\d+)(?:/(\d{4}))? (\d+):(\d+):(\d+)\.(\d+)\S*  (\w+),(.*)")
_ME = 0x401  # the flags of somebody who is a player (0x400) and yours (0x1)


class Listener(Source):
    _POLL = 0.5
    _EVENTS = ("ENCOUNTER_END", "CHALLENGE_MODE_END", "PARTY_KILL", "UNIT_DIED")

    def listen(self) -> None:
        logs = LogFamily(self._folders(), "WoWCombatLog*.txt")
        self.problem = self.profile.setup
        while not self.stopping.wait(self._POLL):
            lines = logs.new_lines()
            if lines:
                self.heard_at, self.problem = time.time(), ""
            for line in lines:
                if any(event in line for event in self._EVENTS) and (found := _LINE.match(line)):
                    self._hear(found.group(8), next(csv.reader([found.group(9)])), _when(found.groups()[:7]))

    def _folders(self) -> list[Path]:
        """The Logs folders of the versions that are installed side by side, such as _retail_ and _classic_."""
        folder = install_folder(self.game, self.profile.steam_ids, "Logs")
        if folder is None:
            return []
        sides = [each / "Logs" for each in folder.parent.glob("_*_")] if folder.name.startswith("_") else []
        return sides or [folder / "Logs"]

    def _hear(self, event: str, values: list[str], at: float) -> None:
        if event == "ENCOUNTER_END" and values[4:5] == ["1"]:
            self.play("boss", at=at)
        elif event == "CHALLENGE_MODE_END" and values[1:2] == ["1"]:
            self.play("keystone", at=at, final=True)
        elif event == "PARTY_KILL" and _is_me(values[2:3]) and values[4:5] and values[4].startswith("Player-"):
            self.play("kill", at=at)
        elif event == "UNIT_DIED" and _is_me(values[6:7]) and values[8:9] != ["1"]:  # 1: a hunter who only pretends
            self.play("death", at=at)


def _is_me(flags: Sequence[str]) -> bool:
    try:
        return int(flags[0], 16) & _ME == _ME
    except (IndexError, ValueError):
        return False


def _when(parts: Sequence[Any]) -> float:
    """The moment as time.time() counts it. Older versions of the game don't write the year."""
    month, day, year, hour, minute, second = (int(part or time.localtime().tm_year) for part in parts[:6])
    try:
        return time.mktime((year, month, day, hour, minute, second, 0, 0, -1)) + float(f"0.{parts[6]}")
    except (OverflowError, ValueError):
        return time.time()
