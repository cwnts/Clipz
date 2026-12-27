"""Minecraft: Java Edition writes the chat into its log, and with it every advancement and every death.

The words are those of the English game. In a world of your own the game logs them in English whatever its language is.
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from .. import sysinfo
from .base import RunningGame, Source
from .files import LogFamily

_HEAD = re.compile(r"^(?:\[[^\]]*\]:?\s*|\([^)]*\):?\s*)+")  # [12:34:56] [Render thread/INFO]: [System] [CHAT]
_COLOUR = re.compile("§.")
_NAMED = re.compile(r"Setting user: (\S+)")
_DEATH = re.compile(
    r"(\w+) (?:"
    r"was (?:slain|shot|killed|blown up|pricked|doomed|impaled|squashed|squished|skewered|burned|burnt|roasted|struck|frozen"
    r"|stung|obliterated|smashed|speared|pummeled|fireballed|poked)\b"
    r"|died\b|drowned|blew up|fell (?:from|off|out|into|while|too)|froze to death|starved to death|burned to death|suffocated in|withered away|walked into"
    r"|went up in flames|went off with a bang|hit the ground too hard|experienced kinetic energy|tried to swim in lava"
    r"|discovered the floor|left the confines of|didn't want to live)"
)

# Where launchers keep their games. A star stands for every pack that the player has installed.
_PLACES = (
    ".minecraft", "minecraft", "PrismLauncher/instances/*/.minecraft", "PrismLauncher/instances/*/minecraft",
    "MultiMC/instances/*/.minecraft", "multimc/instances/*/.minecraft", "ModrinthApp/profiles/*",
    "com.modrinth.theseus/profiles/*", "curseforge/minecraft/Instances/*", "ATLauncher/instances/*",
    "gdlauncher_carbon/data/instances/*/instance",
)  # fmt: skip


def _roots() -> list[Path]:
    home = Path.home()
    if sysinfo.IS_WINDOWS:
        return [Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming"), home]
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support", home / "Documents"]
    return [home, home / ".local" / "share", *(home / ".var" / "app").glob("*/data"), *(home / ".var" / "app").glob("*inecraft*")]


def game_folders(game: RunningGame) -> list[Path]:
    """The folder that the running game works in, or everywhere it could be when the system won't tell."""
    argv = sysinfo.process_argv(game.pid) or [] if game.pid else []
    told = [Path(value) for name, value in zip(argv, argv[1:]) if name == "--gameDir"]
    try:
        told.append(Path(os.readlink(f"/proc/{game.pid}/cwd")))
    except OSError:
        pass
    own = [folder for folder in told if (folder / "logs").is_dir()]
    return own[:1] or [folder for root in _roots() for place in _PLACES for folder in root.glob(place) if folder.is_dir()]


class Listener(Source):
    _POLL = 0.5
    _PATIENCE = 90.0  # a game with many mods takes its time before it writes the first line
    _SAID_TWICE = 5.0  # in a world of your own the server and the chat both report an advancement

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._me = self.settings.player_name
        self._reported: dict[tuple[str, str], float] = {}

    def listen(self) -> None:
        logs = LogFamily([folder / "logs" for folder in game_folders(self.game)], "latest.log")
        started, path = time.monotonic(), None
        while not self.stopping.wait(self._POLL):
            lines = logs.new_lines()
            if logs.path and logs.path != path:
                path = logs.path
                self._find_name(path)
            if lines:
                self.heard_at, self.problem = time.time(), ""
                for line in lines:
                    self._hear(line)
            elif not path and time.monotonic() - started > self._PATIENCE:
                self.problem = "Clipz could not find the log of this game. It can read Minecraft: Java Edition only."

    def _find_name(self, log: Path) -> None:
        """The game says who plays it in the first lines of its log."""
        try:
            with log.open("rb") as file:
                beginning = file.read(2 << 20)
        except OSError:
            return
        for line in beginning.decode("utf-8", "replace").splitlines():
            self._learn_name(line)

    def _learn_name(self, line: str) -> None:
        found = _NAMED.search(line)
        if found and not self.settings.player_name:
            self._me = found.group(1)

    def _hear(self, line: str) -> None:
        self._learn_name(line)
        text = _HEAD.sub("", _COLOUR.sub("", line)).strip()
        if not self._me or self._me not in text:
            return
        if text.startswith(f"{self._me} has completed the challenge ["):
            self._once("challenge", text)
        elif re.match(rf"{re.escape(self._me)} has (?:made the advancement|reached the goal|just earned the achievement) \[", text):
            self._once("advancement", text)
        elif death := _DEATH.match(text):
            if death.group(1) == self._me:
                self._once("death", text)
            elif re.search(rf" (?:by|from|escape|fighting|hurt|as|of|to) {re.escape(self._me)}(?: (?:using|with|wielding) .*)?$", text):
                self._once("kill", text)

    def _once(self, key: str, text: str) -> None:
        now = time.time()
        if now - self._reported.get((key, text), 0.0) > self._SAID_TWICE:
            self.play(key, at=now)
        self._reported[key, text] = now
