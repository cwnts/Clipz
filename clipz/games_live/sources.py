"""Starts what listens to a game. Every way to listen is a module of its own, loaded only when its game is played."""

from __future__ import annotations

from collections.abc import Callable

from . import GameProfile, GameSettings, profile_of
from .base import Play, RunningGame, Source

_SCREEN = "screen"
_ENGINE = "valve"  # the engine listens to these games itself


def open_source(
    profile: GameProfile, settings: GameSettings, game: RunningGame, report: Callable[[Play], None]
) -> Source:
    """What listens to `game`, not started yet. Raises LookupError for a source that no module here provides."""
    return _listener(profile.source)(profile, settings, game, report)


def open_screen(settings: GameSettings, game: RunningGame, report: Callable[[Play], None]) -> Source | None:
    """What watches the screen for the pictures that the player has picked in this game, or None without any."""
    if not any(cue.on for cue in settings.cues):
        return None
    how = "Clipz looks for the pictures that you picked."
    return open_source(GameProfile(name=game.name, source=_SCREEN, plays=(), how=how), settings, game, report)


def open_sources(settings: GameSettings, game: RunningGame, report: Callable[[Play], None]) -> list[Source]:
    """Everything that should listen to `game` with these settings, not started yet."""
    if not settings.enabled:
        return []
    profile, watching = profile_of(game.name), open_screen(settings, game, report)
    found = [watching] if watching else []
    if profile and profile.source != _ENGINE and profile.here() and any(settings.plays.values()):
        found.insert(0, open_source(profile, settings, game, report))
    return found


def _listener(source: str) -> type[Source]:
    # Written out, because the packaged apps contain only the modules that somebody imports by name.
    match source:
        case "rocketleague":
            from .rocketleague import Listener
        case "league":
            from .league import Listener
        case "siege":
            from .siege import Listener
        case "warthunder":
            from .warthunder import Listener
        case "source_console":
            from .source_console import Listener
        case "minecraft":
            from .minecraft import Listener
        case "warcraft":
            from .warcraft import Listener
        case "elite":
            from .elite import Listener
        case "formula1":
            from .formula1 import Listener
        case "screen":
            from .screen import Listener
        case _:
            raise LookupError(f"nothing listens to {source!r}")
    return Listener
