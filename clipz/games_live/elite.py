"""Elite Dangerous keeps a journal for other programs: a file for every session, with one JSON object in a line."""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path

from .base import Source
from .files import LogFamily, user_folders

_JOURNALS = Path("Frontier Developments", "Elite Dangerous")
_PLAYS = {"PVPKill": "kill", "Died": "death"}


class Listener(Source):
    _POLL = 0.5

    def listen(self) -> None:
        folders = [folder / _JOURNALS for folder in user_folders("Saved Games", self.profile.steam_ids, self.game.pid)]
        journal = LogFamily(folders, "Journal*.log")
        if not any(folder.is_dir() for folder in folders):
            self.problem = "Clipz could not find the journal of Elite Dangerous in the folder Saved Games."
        while not self.stopping.wait(self._POLL):
            for line in journal.new_lines():
                self.heard_at, self.problem = time.time(), ""
                if any(event in line for event in _PLAYS):
                    self._hear(line)

    def _hear(self, line: str) -> None:
        try:
            entry = json.loads(line)
            key = _PLAYS.get(entry.get("event"))
            at = dt.datetime.fromisoformat(entry["timestamp"]).timestamp()
        except (AttributeError, KeyError, TypeError, ValueError):
            return
        if key:
            self.play(key, at=min(at, time.time()))
