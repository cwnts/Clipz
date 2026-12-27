"""Games on Valve's Source engine write their console into a file when they are started with -condebug.

A kill reads "Name killed Name with scattergun. (crit)" in it, and Garry's Mod writes "… using weapon_crowbar".
"""

from __future__ import annotations

import re
import time
from typing import Any

from .base import Source, Streak
from .files import LogFile, install_folder, player_names, written_lately

_STAMP = re.compile(r"^\d\d/\d\d/\d{4} - \d\d:\d\d:\d\d: ")  # with con_timestamp 1


class Listener(Source):
    _POLL = 0.5
    _PATIENCE = 60.0  # the game writes hundreds of lines while it starts

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._streak = Streak()
        self._me = ""

    def listen(self) -> None:
        self._me = next(iter(player_names(self.settings.player_name)), "")
        if not self._me:
            self.problem = f"Enter your {self.profile.name} name in Clipz, so that it knows which kills are yours."
            return
        where = str(self.profile.options["log"])
        folder = install_folder(self.game, self.profile.steam_ids, where.partition("/")[0])
        if folder is None:
            self.problem = f"Clipz could not find the folder of {self.profile.name}."
            return
        log, started = LogFile(folder / where), time.monotonic()
        while not self.stopping.wait(self._POLL):
            lines = log.new_lines()
            if lines:
                self.heard_at, self.problem = time.time(), ""
                for line in lines:
                    self._hear(_STAMP.sub("", line))
            elif not (self.heard_at or self.problem) and time.monotonic() - started > self._PATIENCE:
                self.problem = "" if written_lately(log.path) else self.profile.setup

    def _hear(self, line: str) -> None:
        now = time.time()
        if line.startswith(f"{self._me} killed "):
            self.play("kill", at=now)
            streak = self._streak.add(now)
            if streak != "kill":
                self.play(streak, at=now)
        elif self._is_death(line):
            self.play("death", at=now)

    def _is_death(self, line: str) -> bool:
        rest = line[len(self._me) :].strip(" .!") if line.startswith(f"{self._me} ") else ""
        if rest in ("died", "suicided") or rest.startswith("was killed by "):
            return True
        killed = f" killed {self._me}"
        return f"{killed} with " in line or f"{killed} using " in line or line.rstrip(" .").endswith(killed)
