"""The games Clipz can clip by itself: which plays it catches in each, and what the player chose.

Every game here reports its plays in a way its makers allow: an official local interface, a log or a replay file that
the game writes itself. Clipz never reads a game's memory and never puts code into a game, so anti-cheat software has
nothing to object to. Any other game can be taught by pointing at a kill icon or a word on the screen, see `screen`.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field, replace
from typing import Any

from ..games import canonical_game

#: Clipping loud moments listens to the microphone through PipeWire.
LOUD_WORKS_HERE = sys.platform.startswith("linux")


@dataclass(frozen=True)
class PlayType:
    """Something that can happen in a game and be worth a clip."""

    key: str  # stays the same forever: it is what the settings file contains
    name: str  # for the settings page
    label: str  # what the clip is called, see catalog.event_title()
    rank: int = 10  # when several plays share a clip, the highest one names it
    on: bool = False  # caught unless the player says otherwise


KILL = PlayType("kill", "Every kill", "Kill", 10)
HEADSHOT = PlayType("headshot", "Headshots", "Headshot", 14)
DOUBLE = PlayType("double", "Double kills", "DoubleKill", 20)
TRIPLE = PlayType("triple", "Triple kills", "TripleKill", 30, True)
QUAD = PlayType("quad", "Quad kills", "QuadKill", 40, True)
ACE = PlayType("ace", "Aces", "Ace", 50, True)
MULTI = PlayType("multi", "Five kills or more", "MultiKill", 50, True)
ASSIST = PlayType("assist", "Assists", "Assist", 6)
DEATH = PlayType("death", "Your deaths", "Death", 4)
WIN = PlayType("win", "Match wins", "Victory", 45, True)


@dataclass(frozen=True)
class GameProfile:
    name: str  # as canonical_game() spells it
    source: str  # the module of this package that listens to it; "valve" is the game-state listener in autoclip
    plays: tuple[PlayType, ...]
    how: str  # where the plays come from, one sentence for the settings page
    setup: str = ""  # what the player has to do once, if Clipz can't do it for them
    needs_name: bool = False  # the data names players but doesn't say which one is you
    steam_ids: tuple[str, ...] = ()
    systems: tuple[str, ...] = ("linux", "win32", "darwin")  # where the game and its data exist
    buffer_seconds: int = 0  # it only reports after a round, so the replay buffer must reach back this far
    options: dict[str, Any] = field(default_factory=dict)  # for the source, e.g. where a log is

    def here(self) -> bool:
        return sys.platform in self.systems


def _console(name: str, app_id: str, folder: str) -> GameProfile:
    return GameProfile(
        name=name,
        source="source_console",
        plays=(KILL, replace(DOUBLE, on=True), TRIPLE, QUAD, MULTI, DEATH),
        how="Read from the console log that the game writes itself.",
        setup="In Steam, right-click the game, open Properties and add -condebug to the launch options.",
        steam_ids=(app_id,),
        options={"log": f"{folder}/console.log"},
    )


PROFILES: tuple[GameProfile, ...] = (
    GameProfile(
        name="Counter-Strike 2",
        source="valve",
        plays=(
            KILL, HEADSHOT, DOUBLE, TRIPLE, QUAD, ACE,
            PlayType("knife", "Knife kills", "KnifeKill", 35, True),
            PlayType("zeus", "Zeus kills", "ZeusKill", 25),
            PlayType("defuse", "Bomb defuses", "BombDefuse", 22, True),
            PlayType("mvp", "Round MVPs", "RoundMVP", 18),
            ASSIST, DEATH, replace(WIN, on=False),
        ),
        how="The game reports your kills to Clipz through its official game-state interface.",
        steam_ids=("730",),
    ),
    GameProfile(
        name="Dota 2",
        source="valve",
        plays=(
            KILL, replace(DOUBLE, on=True), TRIPLE,
            PlayType("quad", "Ultra kills", "UltraKill", 40, True),
            PlayType("ace", "Rampages", "Rampage", 50, True),
            PlayType("streak", "Kill streaks", "KillStreak", 24, True),
            PlayType("aegis", "Picking up the Aegis", "Aegis", 21),
            ASSIST, DEATH, WIN,
        ),
        how="The game reports your kills to Clipz through its official game-state interface.",
        setup="In Steam, right-click Dota 2, open Properties and add -gamestateintegration to the launch options.",
        steam_ids=("570",),
    ),
    GameProfile(
        name="Rainbow Six Siege",
        source="siege",
        plays=(
            KILL, HEADSHOT, replace(DOUBLE, on=True), TRIPLE, QUAD, ACE,
            PlayType("clutch", "Clutches", "Clutch", 42, True),
            DEATH,
        ),
        how="Read from the match replay that the game saves after every round.",
        setup="In the game's settings, keep Match Replay turned on.",
        steam_ids=("359550",),
        systems=("win32",),
        buffer_seconds=330,
    ),
    GameProfile(
        name="Rocket League",
        source="rocketleague",
        plays=(
            PlayType("goal", "Goals", "Goal", 20, True),
            PlayType("special_goal", "Aerial and other special goals", "SpecialGoal", 30, True),
            PlayType("hattrick", "Hat tricks", "HatTrick", 45, True),
            PlayType("epic_save", "Epic saves", "EpicSave", 28, True),
            PlayType("save", "Saves", "Save", 16),
            PlayType("assist", "Assists", "Assist", 12),
            PlayType("demo", "Demolitions", "Demolition", 14),
            WIN,
        ),
        how="The game reports goals and saves to Clipz through its official Stats API.",
        steam_ids=("252950",),
        systems=("win32", "linux"),
    ),
    GameProfile(
        name="League of Legends",
        source="league",
        plays=(
            KILL, replace(DOUBLE, on=True), TRIPLE,
            PlayType("quad", "Quadra kills", "QuadraKill", 40, True),
            PlayType("penta", "Pentakills", "PentaKill", 50, True),
            PlayType("team_ace", "Aces of your team", "TeamAce", 26, True),
            PlayType("steal", "Stolen dragons and barons", "ObjectiveSteal", 44, True),
            PlayType("baron", "Baron kills", "BaronKill", 22),
            PlayType("dragon", "Dragon kills", "DragonKill", 13),
            ASSIST, DEATH, WIN,
        ),
        how="The game reports your kills to Clipz through Riot's official live data.",
        systems=("win32", "darwin"),
    ),
    GameProfile(
        name="War Thunder",
        source="warthunder",
        plays=(replace(KILL, on=True), replace(DOUBLE, on=True), TRIPLE, QUAD, MULTI, DEATH),
        how="The game shows its battle log to programs on this computer, and Clipz reads it there.",
        needs_name=True,
        steam_ids=("236390",),
    ),
    GameProfile(
        name="Minecraft",
        source="minecraft",
        plays=(
            PlayType("challenge", "Challenges", "Challenge", 40, True),
            PlayType("advancement", "Advancements", "Advancement", 20, True),
            replace(KILL, name="Player kills", on=True),
            DEATH,
        ),
        how="Read from the log that the game writes itself.",
    ),
    GameProfile(
        name="World of Warcraft",
        source="warcraft",
        plays=(
            PlayType("boss", "Boss kills", "BossKill", 40, True),
            PlayType("keystone", "Mythic+ runs in time", "MythicPlus", 45, True),
            replace(KILL, name="Player kills", on=True),
            DEATH,
        ),
        how="Read from the combat log that the game writes itself.",
        setup="Turn on advanced combat logging in the game's network settings. Then type /combatlog in the chat each time you start to play.",
        systems=("win32", "darwin", "linux"),
    ),
    GameProfile(
        name="Elite Dangerous",
        source="elite",
        plays=(replace(KILL, name="Commander kills", on=True), DEATH),
        how="Read from the flight journal that the game writes for other programs.",
        steam_ids=("359320",),
        systems=("win32", "linux"),
    ),
    *(
        GameProfile(
            name=name,
            source="formula1",
            plays=(
                PlayType("overtake", "Overtakes", "Overtake", 14),
                PlayType("fastest_lap", "Fastest laps", "FastestLap", 24, True),
                PlayType("collision", "Collisions", "Collision", 16),
                replace(WIN, name="Race wins", label="RaceWin"),
            ),
            how="The game sends its official telemetry to Clipz.",
            setup="In the game's settings, open Telemetry and turn on UDP telemetry (port 20777).",
            steam_ids=(app_id,),
            systems=("win32", "linux"),
        )
        for name, app_id in (("F1 25", "3059520"), ("F1 24", "2488620"), ("F1 23", "2108330"))
    ),
    _console("Team Fortress 2", "440", "tf"),
    _console("Counter-Strike: Source", "240", "cstrike"),
    _console("Half-Life 2: Deathmatch", "320", "hl2mp"),
    _console("Garry's Mod", "4000", "garrysmod"),
    _console("Day of Defeat: Source", "300", "dod"),
)

_BY_NAME = {profile.name.lower(): profile for profile in PROFILES}


def profile_of(game: str) -> GameProfile | None:
    """What Clipz can catch in `game` by itself, or None when it has to be taught."""
    return _BY_NAME.get(canonical_game(game).lower())


# ------------------------------------------------------------------ what the player chose


@dataclass
class Cue:
    """Something the player pointed at in one of their clips: whenever it appears again, that is a play."""

    name: str  # their own word for it, such as "Kill"
    image: str  # the picture to look for, a file in cues_folder()
    area: tuple[float, float, float, float]  # x, y, width and height of it on the screen, 0 to 1
    strictness: float = 0.5  # 0 accepts anything similar, 1 only the exact same picture
    on: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "image": self.image, "area": list(self.area), "strictness": self.strictness, "on": self.on}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Cue | None:
        try:
            x, y, width, height = (min(1.0, max(0.0, float(each))) for each in data["area"])
            name, image = str(data["name"]).strip(), str(data["image"])
            strictness = min(1.0, max(0.0, float(data.get("strictness", 0.5))))
        except (KeyError, TypeError, ValueError):
            return None
        if not name or not image or width <= 0 or height <= 0:
            return None
        return cls(name, image, (x, y, width, height), strictness, bool(data.get("on", True)))


@dataclass
class GameSettings:
    """How one game is clipped. Without a word from the player these are the defaults."""

    game: str
    enabled: bool = True
    plays: dict[str, bool] = field(default_factory=dict)  # by PlayType.key, complete
    before: int = 0  # seconds of play before the first moment; 0 follows the general setting
    after: int = 0  # seconds after the last one; 0 follows the general setting
    loud: bool = False  # also clip when it gets loud
    player_name: str = ""  # for games with `needs_name`
    cues: list[Cue] = field(default_factory=list)

    def catches(self, key: str) -> bool:
        return self.enabled and bool(self.plays.get(key, False))

    def catches_anything(self) -> bool:
        return self.enabled and (any(self.plays.values()) or self.loud or any(cue.on for cue in self.cues))


def _defaults(game: str) -> GameSettings:
    profile = profile_of(game)
    plays = {play.key: play.on for play in profile.plays} if profile else {}
    return GameSettings(game=canonical_game(game), plays=plays)


def _stored(cfg: dict[str, Any], game: str) -> dict[str, Any]:
    games = cfg.get("autoclip", {}).get("games")
    found = games.get(canonical_game(game)) if isinstance(games, dict) else None
    return found if isinstance(found, dict) else {}


def _seconds(value: Any) -> int:
    try:
        return min(300, max(0, int(value)))
    except (TypeError, ValueError):
        return 0


def settings_for(cfg: dict[str, Any], game: str) -> GameSettings:
    """The player's choices for `game` on top of the defaults. A broken entry never stops the engine."""
    settings, stored = _defaults(game), _stored(cfg, game)
    settings.enabled = bool(stored.get("enabled", True))
    chosen = stored.get("plays")
    if isinstance(chosen, dict):
        settings.plays.update({key: bool(on) for key, on in chosen.items() if key in settings.plays})
    settings.before, settings.after = _seconds(stored.get("before")), _seconds(stored.get("after"))
    settings.loud = bool(stored.get("loud", False))
    settings.player_name = str(stored.get("player_name") or "").strip()
    cues = stored.get("cues")
    if isinstance(cues, list):
        settings.cues = [cue for cue in (Cue.from_dict(each) for each in cues if isinstance(each, dict)) if cue]
    return settings


def store_settings(cfg: dict[str, Any], settings: GameSettings) -> None:
    """Write `settings` into `cfg`, but only what differs from the defaults, so that better defaults reach everybody."""
    defaults = _defaults(settings.game)
    entry: dict[str, Any] = {}
    if not settings.enabled:
        entry["enabled"] = False
    plays = {key: on for key, on in settings.plays.items() if on != defaults.plays.get(key)}
    if plays:
        entry["plays"] = plays
    for key in ("before", "after", "loud", "player_name"):
        value = getattr(settings, key)
        if value:
            entry[key] = value
    if settings.cues:
        entry["cues"] = [cue.as_dict() for cue in settings.cues]
    games = cfg.setdefault("autoclip", {}).setdefault("games", {})
    if entry:
        games[settings.game] = entry
    else:
        games.pop(settings.game, None)


def configured_games(cfg: dict[str, Any]) -> list[str]:
    """Games the player has changed something for."""
    games = cfg.get("autoclip", {}).get("games")
    return sorted(games) if isinstance(games, dict) else []


# ------------------------------------------------------------------ in words

_PROPER = {"Zeus", "Mythic+"}  # keep their capital in the middle of a sentence


def listed(words: list[str]) -> str:
    """"a", "a and b" or "a, b and c"."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def in_words(settings: GameSettings) -> str:
    """Everything that is caught in a game, in one line: "Double kills, triple kills, quad kills and 3 more"."""
    if not settings.enabled:
        return "Off"
    profile = profile_of(settings.game)
    names = [play.name for play in profile.plays if settings.catches(play.key)] if profile else []
    names += [f"“{cue.name}”" for cue in settings.cues if cue.on]
    if settings.loud and LOUD_WORKS_HERE:
        names.append("Loud moments")
    if not names:
        return "Nothing is ticked, so nothing is clipped" if profile else "Show Clipz what a play looks like here"
    shown = names if len(names) <= 4 else names[:3]
    words = [shown[0], *(name if name.split()[0] in _PROPER else name[:1].lower() + name[1:] for name in shown[1:])]
    if len(shown) < len(names):
        words.append(f"{len(names) - len(shown)} more")
    return listed(words)
