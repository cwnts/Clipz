"""Counter-Strike 2 and Dota 2 report what the player does to a local address, through Valve's Game State Integration.

The games read that address from a small file in their own folder, see `integrations`. Every report describes the
moment it was sent, so the analyzers here compare it with the one before.
"""

from __future__ import annotations

import json
import math
import socketserver
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .games import canonical_game
from .games_live.base import Play, Streak


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


# ------------------------------------------------------------------ Counter-Strike 2


@dataclass(frozen=True)
class _Player:
    """What the player at this computer has done and holds, as one report has it."""

    kills: int  # in this round
    headshots: int  # in this round
    assists: int  # in this match, like the next two
    deaths: int
    mvps: int
    health: int
    money: int
    weapon: str  # in their hands: "knife", "zeus" or ""
    team: str

    @classmethod
    def read(cls, player: dict[str, Any]) -> _Player:
        state, match = _as_dict(player.get("state")), _as_dict(player.get("match_stats"))
        weapons = [_as_dict(weapon) for weapon in _as_dict(player.get("weapons")).values()]
        held = next((weapon for weapon in weapons if weapon.get("state") in ("active", "reloading")), {})
        return cls(
            kills=_as_int(state.get("round_kills")),
            headshots=_as_int(state.get("round_killhs")),
            assists=_as_int(match.get("assists")),
            deaths=_as_int(match.get("deaths")),
            mvps=_as_int(match.get("mvps")),
            health=_as_int(state.get("health", 100)),
            money=_as_int(state.get("money")),
            weapon="knife" if held.get("type") == "Knife" else "zeus" if held.get("name") == "weapon_taser" else "",
            team=str(player.get("team") or ""),
        )


class CS2GSIAnalyzer:
    """Finds the player's own plays in what Counter-Strike 2 reports."""

    _MULTI = {2: "double", 3: "triple", 4: "quad"}
    _MOST = 10  # so many enemies a round has at most. On training maps it goes on for hundreds.
    _WITHOUT_ROUNDS = {"deathmatch", "gungameprogressive", "survival", "training"}
    _QUICK = 5.0  # there, only kills this close together are a multi-kill
    # A knife or Zeus kill pays differently from one just before the player has changed weapons.
    _REWARDS = {"knife": range(700, 5000), "zeus": range(1, 151)}

    def __init__(self) -> None:
        self.busy_until = 0.0  # what happens until then belongs together, see Collector
        self._streak = Streak(self._QUICK)
        self._start_afresh()

    def _start_afresh(self) -> None:
        self._last: _Player | None = None  # without it, a report only shows where the player stands
        self._watching = True  # the last report was about somebody else
        self._phase = self._bomb = ""
        self._round_over_at = 0.0
        self._defused_at = 0.0  # when the bomb was defused in the round that ended last, 0 if it was not
        self._match_over = False

    def inspect(self, payload: dict[str, Any], now: float | None = None) -> list[Play]:
        """What the player has done since the last report."""
        now = time.time() if now is None else now
        provider, player = _as_dict(payload.get("provider")), _as_dict(payload.get("player"))
        match, current_round = _as_dict(payload.get("map")), _as_dict(payload.get("round"))
        self.busy_until = 0.0
        if not (current_round or player.get("state")) or match.get("phase") == "warmup":
            self._start_afresh()
            return []

        phase, bomb = str(current_round.get("phase") or ""), str(current_round.get("bomb") or "")
        if bomb == "defused" and self._bomb != "defused":
            self._defused_at = now
        if phase == "over" and self._phase != "over":
            self._round_over_at = now
            if bomb != "defused":
                self._defused_at = 0.0
        self._phase, self._bomb = phase, bomb
        rounds = match.get("mode") not in self._WITHOUT_ROUNDS

        # While dead or watching, the reports are about somebody else. Never clip their play.
        me, shown = provider.get("steamid"), player.get("steamid")
        if (me and shown and me != shown) or not _as_dict(player.get("state")):
            self._watching = True
            return self._result(match, now) if rounds else []

        last, self._last = self._last, _Player.read(player)
        plays = self._compare(last, self._last, rounds, now) if last else []
        self._watching = False
        if rounds and phase == "live" and self._last.health > 0:
            self.busy_until = math.inf
        return plays + (self._result(match, now) if rounds else [])

    def _compare(self, last: _Player, player: _Player, rounds: bool, now: float) -> list[Play]:
        plays: list[Play] = []
        kills = max(0, player.kills - last.kills)
        if kills:
            plays += [Play("kill", now)] * kills
            if player.headshots > last.headshots:
                plays.append(Play("headshot", now))
            if weapon := self._killed_with(last, player):
                plays.append(Play(weapon, now))
            plays += self._multi_kill(player.kills, now) if rounds else self._quick_kills(kills, now)
        if not self._watching:  # what happened while the reports were about somebody else can be long ago
            plays += [Play("assist", now)] * (player.assists > last.assists)
            plays += [Play("death", now)] * (player.deaths > last.deaths)
        if player.mvps > last.mvps:
            plays.append(Play("mvp", self._round_over_at or now))
            if self._defused_at and player.team == "CT":  # who defuses the bomb always becomes the MVP
                plays.append(Play("defuse", self._defused_at))
        return plays

    def _multi_kill(self, kills: int, now: float) -> list[Play]:
        if kills in self._MULTI:
            return [Play(self._MULTI[kills], now)]
        return [Play("ace", now, "" if kills == 5 else f"{kills}K")] if 5 <= kills <= self._MOST else []

    def _quick_kills(self, kills: int, now: float) -> list[Play]:
        key = [self._streak.add(now) for _ in range(kills)][-1]
        return [] if key == "kill" else [Play("ace" if key == "multi" else key, now)]

    def _killed_with(self, last: _Player, player: _Player) -> str:
        """Whether a kill was made with the knife or the Zeus."""
        if not player.weapon or last.weapon != player.weapon:
            return ""
        paid = player.money - last.money  # nothing in some modes, or when the player has all the money they can have
        return player.weapon if paid <= 0 or paid in self._REWARDS[player.weapon] else ""

    def _result(self, match: dict[str, Any], now: float) -> list[Play]:
        before, self._match_over = self._match_over, match.get("phase") == "gameover"
        if before or not self._match_over or self._last is None:
            return []
        scores = {team: _as_int(_as_dict(match.get(f"team_{team.lower()}")).get("score")) for team in ("CT", "T")}
        mine = scores.pop(self._last.team, -1)
        return [Play("win", now, final=True)] if mine > max(scores.values()) else []


# ------------------------------------------------------------------ Dota 2


@dataclass(frozen=True)
class _Hero:
    """What the player has done in this match, and whether they hold the Aegis."""

    kills: int
    deaths: int
    assists: int
    streak: int  # kills without dying
    aegis: bool
    won: bool


class Dota2GSIAnalyzer:
    """Finds the player's own plays in what Dota 2 reports."""

    _QUICK = 18.0  # the game itself gives this many seconds for the next kill of a multi-kill
    _STREAKS = {
        3: "KillingSpree", 4: "Dominating", 5: "MegaKill", 6: "Unstoppable", 7: "WickedSick", 8: "MonsterKill", 9: "Godlike",
    }  # fmt: skip

    def __init__(self, min_kill_streak: int = 3) -> None:
        self.busy_until = 0.0  # what happens until then belongs together, see Collector
        self._shortest_streak = max(min(self._STREAKS), min_kill_streak)
        self._quick = Streak(self._QUICK)
        self._match: Any = None
        self._last: _Hero | None = None

    def inspect(self, payload: dict[str, Any], now: float | None = None) -> list[Play]:
        """What the player has done since the last report."""
        now = time.time() if now is None else now
        player, match = _as_dict(payload.get("player")), _as_dict(payload.get("map"))
        if "kills" not in player:  # the menu, or somebody else's match, where every player is listed below their team
            self._last = None
            return []
        if match.get("matchid") != self._match:
            self._match, self._last = match.get("matchid"), None
        last, self._last = self._last, self._read(payload)
        return self._compare(last, self._last, now) if last else []

    @staticmethod
    def _read(payload: dict[str, Any]) -> _Hero:
        player, items = payload["player"], _as_dict(payload.get("items"))
        winner = _as_dict(payload.get("map")).get("win_team")
        return _Hero(
            kills=_as_int(player.get("kills")),
            deaths=_as_int(player.get("deaths")),
            assists=_as_int(player.get("assists")),
            streak=_as_int(player.get("kill_streak")),
            aegis=any(_as_dict(items.get(f"slot{number}")).get("name") == "item_aegis" for number in range(9)),
            won=bool(winner) and winner == player.get("team_name"),
        )

    def _compare(self, last: _Hero, hero: _Hero, now: float) -> list[Play]:
        plays: list[Play] = []
        for _ in range(hero.kills - last.kills):
            key = self._quick.add(now)
            plays.append(Play("kill", now))
            if key != "kill":
                plays.append(Play("ace" if key == "multi" else key, now))
            self.busy_until = now + self._QUICK
        if hero.streak > last.streak and hero.streak >= self._shortest_streak:
            plays.append(Play("streak", now, self._STREAKS.get(hero.streak, "BeyondGodlike")))
        plays += [Play("assist", now)] * (hero.assists > last.assists)
        plays += [Play("death", now)] * (hero.deaths > last.deaths)
        plays += [Play("aegis", now)] * (hero.aegis and not last.aegis)
        plays += [Play("win", now, final=True)] * (hero.won and not last.won)
        return plays


# ------------------------------------------------------------------ the listener


class _LocalServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        """Skips looking up this computer's name: macOS would ask if Clipz may "find devices on local networks"."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = str(self.server_address[0]), int(self.server_address[1])


class GameStateListener:
    """The local address that the games report to."""

    _LONGEST = 256 * 1024

    def __init__(
        self, host: str, port: int, hear: Callable[[str, list[Play], float], None], *, min_kill_streak: int = 3
    ) -> None:
        """`hear` gets the game, what the player has just done, and until when more of it belongs together."""
        self.state: dict[str, Any] = {"listening": False, "error": "", "last_payload_at": 0.0, "last_game": ""}
        self._host, self._port, self._hear = host, port, hear
        self._cs2, self._dota2 = CS2GSIAnalyzer(), Dota2GSIAnalyzer(min_kill_streak)
        self._one_at_a_time = threading.Lock()
        self._server: _LocalServer | None = None

    def start(self) -> None:
        take_in = self._take_in

        class Handler(BaseHTTPRequestHandler):
            timeout = 10.0

            def do_POST(self) -> None:
                size = _as_int(self.headers.get("Content-Length"))
                try:
                    sent = self.rfile.read(size) if 0 < size <= GameStateListener._LONGEST else b""
                    report = json.loads(sent.decode("utf-8", "replace"))
                except (OSError, ValueError):  # it stopped halfway, or it is not a report
                    report = None
                if isinstance(report, dict):
                    take_in(report)
                self.send_response(200 if isinstance(report, dict) else 400)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                return

        try:
            self._server = _LocalServer((self._host, self._port), Handler)
        except OSError as exc:
            # Never let a busy port take the replay buffer down with it.
            self.state["error"] = f"Cannot listen on {self._host}:{self._port} ({exc.strerror or exc})"
            print(f"[clipz] Counter-Strike 2 and Dota 2 cannot report to Clipz: {self.state['error']}", file=sys.stderr, flush=True)
            return
        self.state["listening"] = True
        threading.Thread(target=self._server.serve_forever, daemon=True, name="clipz-gsi").start()

    def _take_in(self, report: dict[str, Any]) -> None:
        provider = _as_dict(report.get("provider"))
        dota = _as_int(provider.get("appid")) == 570
        game = canonical_game(str(provider.get("name") or ("Dota 2" if dota else "Counter-Strike 2")))
        analyzer = self._dota2 if dota else self._cs2
        with self._one_at_a_time:
            self.state.update(last_payload_at=time.time(), last_game=game)
            self._hear(game, analyzer.inspect(report), analyzer.busy_until)

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self.state["listening"] = False


# ------------------------------------------------------------------ the files that tell the games where to report


def _config_file(host: str, port: int, *data: str) -> str:
    wanted = "\n".join(f'        "{each}" "1"' for each in data)
    return f'''"Clipz Auto-Clipper"
{{
    "uri" "http://{host}:{port}/gsi"
    "timeout" "5.0"
    "buffer" "0.1"
    "throttle" "0.2"
    "heartbeat" "30.0"
    "data"
    {{
{wanted}
    }}
}}
'''


def generate_cs2_gsi_config(host: str = "127.0.0.1", port: int = 7421) -> str:
    """The file that makes Counter-Strike 2 report to Clipz."""
    return _config_file(host, port, "provider", "map", "round", "player_id", "player_state", "player_match_stats", "player_weapons")


def generate_dota2_gsi_config(host: str = "127.0.0.1", port: int = 7421) -> str:
    """The same for Dota 2, which also needs the launch option -gamestateintegration."""
    return _config_file(host, port, "provider", "map", "player", "hero", "abilities", "items")


def install_cs2_gsi_config(target_dir: Path, host: str = "127.0.0.1", port: int = 7421) -> Path:
    """Write that file into the cfg folder of Counter-Strike 2."""
    target_dir.mkdir(parents=True, exist_ok=True)
    out = target_dir / "gamestate_integration_clipz.cfg"
    out.write_text(generate_cs2_gsi_config(host, port), encoding="utf-8")
    # The file of CachyClip, as Clipz was once called, would make the game report everything twice.
    (target_dir / "gamestate_integration_cachyclip.cfg").unlink(missing_ok=True)
    return out
