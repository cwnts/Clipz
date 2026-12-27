"""League of Legends answers questions about the running match on this computer, see Riot's Live Client Data API.

https://developer.riotgames.com/docs/lol#game-client-api
"""

from __future__ import annotations

import time
from typing import Any

from .base import Source
from .local_api import LocalApi

_PORT = 2999
_STREAKS = {2: "double", 3: "triple", 4: "quad", 5: "penta"}
_MONSTERS = {"DragonKill": ("dragon", "Dragon"), "BaronKill": ("baron", "Baron"), "HeraldKill": ("", "Herald")}


def _same(one: Any, other: Any) -> bool:
    """Whether two names mean the same player. Some answers have the tag behind the name ("Name#EUW"), some don't."""
    names = [" ".join(str(name or "").casefold().split()) for name in (one, other)]
    if not all(names):
        return False
    if all("#" in name for name in names):
        return names[0] == names[1]
    return names[0].partition("#")[0] == names[1].partition("#")[0]


class Listener(Source):
    _POLL = 1.0
    _OLD = 5.0  # what happened longer ago than this when we connect belongs to the time before Clipz listened

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._api = LocalApi(int(self.profile.options.get("port", _PORT)), encrypted=True)
        self._new_match()

    def _new_match(self) -> None:
        self._me = self._team = ""
        self._seen = -1.0  # the number of the last event

    def listen(self) -> None:
        while not self.stopping.wait(self._POLL):
            events = self._ask("eventdata")
            if isinstance(events, dict) and isinstance(events.get("Events"), list):
                self.heard_at = time.time()
                self._look([event for event in events["Events"] if isinstance(event, dict)])
        self._api.close()

    def _ask(self, what: str) -> Any:
        return self._api.ask(f"/liveclientdata/{what}")

    def _look(self, events: list[dict[str, Any]]) -> None:
        numbers = [_number(event.get("EventID")) for event in events]
        if numbers and max(numbers) < self._seen:
            self._new_match()
        if not self._me:
            name = self._ask("activeplayername")
            if not isinstance(name, str) or not name:
                return  # still loading, or watching somebody else's match
            self._me = name
        new = [event for event, number in zip(events, numbers) if number > self._seen]
        if not new:
            return
        clock = self._ask("gamestats")
        now, played = time.time(), _number(clock.get("gameTime") if isinstance(clock, dict) else None)
        first_look = self._seen < 0
        self._seen = max(numbers)
        for event in new:
            age = max(0.0, played - _number(event.get("EventTime")))
            if not (first_look and age > self._OLD):
                self._hear(event, now - age)

    def _hear(self, event: dict[str, Any], at: float) -> None:
        what, mine = event.get("EventName"), _same(event.get("KillerName"), self._me)
        helpers = event.get("Assisters")
        helped = isinstance(helpers, list) and any(_same(name, self._me) for name in helpers)
        if what == "ChampionKill":
            if mine:
                self.play("kill", at=at)
            elif helped:
                self.play("assist", at=at)
            elif _same(event.get("VictimName"), self._me):
                self.play("death", at=at)
        elif what == "Multikill" and mine:
            streak = _STREAKS.get(int(_number(event.get("KillStreak"))))
            if streak:
                self.play(streak, at=at)
        elif what in _MONSTERS:
            key, name = _MONSTERS[what]
            if mine and str(event.get("Stolen")).lower() == "true":
                self.play("steal", at=at, label=f"{name}Steal")
            if key and (mine or helped):
                self.play(key, at=at)
        elif what == "Ace":
            if event.get("AcingTeam") and event.get("AcingTeam") == self._my_team():
                self.play("team_ace", at=at)
        elif what == "GameEnd" and str(event.get("Result")).lower() == "win":
            self.play("win", at=at, final=True)

    def _my_team(self) -> str:
        """"ORDER" for blue or "CHAOS" for red."""
        if not self._team:
            for player in self._ask("playerlist") or []:
                names = [player.get(key) for key in ("riotId", "riotIdGameName", "summonerName")] if isinstance(player, dict) else []
                if any(_same(name, self._me) for name in names):
                    self._team = str(player.get("team") or "")
        return self._team


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
