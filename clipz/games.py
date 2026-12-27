"""One name per game, whatever the source calls it, and which program belongs to which game."""

from __future__ import annotations

import re

# Other spellings of a game's name. Counter-Strike 2 still introduces itself as "Counter-Strike: Global Offensive" in
# its game-state data, so its automatic clips and its manual ones used to end up as two different games.
_ALIASES: dict[str, str] = {
    "counter-strike: global offensive": "Counter-Strike 2",
    "counter-strike global offensive": "Counter-Strike 2",
    "counter-strike 2": "Counter-Strike 2",
    "cs:go": "Counter-Strike 2",
    "csgo": "Counter-Strike 2",
    "cs2": "Counter-Strike 2",
    "dota 2": "Dota 2",
    "dota2": "Dota 2",
    "rainbow six siege": "Rainbow Six Siege",
    "rainbow six siege x": "Rainbow Six Siege",
    "rainbowsix": "Rainbow Six Siege",
    "tom clancy's rainbow six siege": "Rainbow Six Siege",
    "tom clancy's rainbow six siege x": "Rainbow Six Siege",
    "tom clancy's rainbow six® siege": "Rainbow Six Siege",
    "tom clancy's rainbow six® siege x": "Rainbow Six Siege",
    "rocket league": "Rocket League",
    "rocket league®": "Rocket League",
    "rocketleague": "Rocket League",
    "call of duty®": "Call of Duty",
    "grand theft auto v legacy": "Grand Theft Auto V",
    "grand theft auto v enhanced": "Grand Theft Auto V",
    "overwatch": "Overwatch 2",
    "overwatch® 2": "Overwatch 2",
    "f1® 25": "F1 25",
    "f1® 24": "F1 24",
    "f1® 23": "F1 23",
}

# The programs of games that people also play without Steam, which would tell us their names itself. Without ".exe" and
# in lower case. Names are spelled the way Steam spells them, so that a game has one name wherever it was bought.
_PROGRAMS: dict[str, str] = {
    "cs2": "Counter-Strike 2",
    "csgo": "Counter-Strike 2",
    "csgo_linux64": "Counter-Strike 2",
    "csgo_osx64": "Counter-Strike 2",
    "dota2": "Dota 2",
    "rainbowsix": "Rainbow Six Siege",
    "rainbowsix_dx11": "Rainbow Six Siege",
    "rainbowsix_vulkan": "Rainbow Six Siege",
    "rocketleague": "Rocket League",
    "valorant-win64-shipping": "VALORANT",
    "league of legends": "League of Legends",
    "leagueoflegends": "League of Legends",
    "r5apex": "Apex Legends",
    "r5apex_dx12": "Apex Legends",
    "fortniteclient-win64-shipping": "Fortnite",
    "fortniteclient-mac-shipping": "Fortnite",
    "overwatch": "Overwatch 2",
    "cod": "Call of Duty",
    "tslgame": "PUBG: BATTLEGROUNDS",
    "escapefromtarkov": "Escape from Tarkov",
    "marvel-win64-shipping": "Marvel Rivals",
    "destiny2": "Destiny 2",
    "haloinfinite": "Halo Infinite",
    "bf6": "Battlefield 6",
    "bf2042": "Battlefield 2042",
    "bfv": "Battlefield V",
    "gta5": "Grand Theft Auto V",
    "gta5_enhanced": "Grand Theft Auto V",
    "rdr2": "Red Dead Redemption 2",
    "minecraft.windows": "Minecraft",
    "robloxplayerbeta": "Roblox",
    "robloxplayer": "Roblox",
    "sober": "Roblox",
    "wow": "World of Warcraft",
    "world of warcraft": "World of Warcraft",
    "wowclassic": "World of Warcraft Classic",
    "hearthstone": "Hearthstone",
    "diablo iv": "Diablo IV",
    "sc2_x64": "StarCraft II",
    "genshinimpact": "Genshin Impact",
    "starrail": "Honkai: Star Rail",
    "zenlesszonezero": "Zenless Zone Zero",
    "osu!": "osu!",
    "among us": "Among Us",
    "fallguys_client_game": "Fall Guys",
    "sotgame": "Sea of Thieves",
    "forzahorizon5": "Forza Horizon 5",
    "deadbydaylight-win64-shipping": "Dead by Daylight",
    "deadbydaylight-egs-shipping": "Dead by Daylight",
    "rustclient": "Rust",
    "aces": "War Thunder",
    "worldoftanks": "World of Tanks",
    "warframe.x64": "Warframe",
    "eldenring": "ELDEN RING",
    "cyberpunk2077": "Cyberpunk 2077",
    "valheim": "Valheim",
    "huntgame": "Hunt: Showdown 1896",
    "hl2_linux": "Team Fortress 2",
    "tf_linux64": "Team Fortress 2",
    "tf_win64": "Team Fortress 2",
    "cstrike_linux64": "Counter-Strike: Source",
    "cstrike_win64": "Counter-Strike: Source",
    "hl2mp_linux64": "Half-Life 2: Deathmatch",
    "hl2mp_win64": "Half-Life 2: Deathmatch",
    "dod_linux64": "Day of Defeat: Source",
    "dod_win64": "Day of Defeat: Source",
    "gmod": "Garry's Mod",
    "elitedangerous64": "Elite Dangerous",
    "f1_25": "F1 25",
    "f1_24": "F1 24",
    "f1_23": "F1 23",
}

_NAMES = {name.lower(): name for name in _PROGRAMS.values()}


def canonical_game(name: str) -> str:
    """The display name for `name`; unknown games come back unchanged."""
    cleaned = " ".join(str(name or "").split())
    key = cleaned.lower().replace("’", "'")
    return _ALIASES.get(key) or _NAMES.get(key, cleaned)


def game_of_program(program: str) -> str:
    """The game that a program such as "RocketLeague.exe" is, or "" when only its folder or window can tell."""
    stem = re.sub(r"\.(exe|x86_64|x86)$", "", program.strip().lower())
    return _PROGRAMS.get(stem, "")


def legacy_names() -> dict[str, str]:
    """Old spellings that a library may still contain, mapped to the name used now (for the database upgrade)."""
    return {old: new for old, new in _ALIASES.items() if old != new.lower()}
