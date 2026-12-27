"""Auto game detection: finds supported games on this PC and writes the config files that let them talk to Clipz.

Counter-Strike 2 and Dota 2 report kills through "Game State Integration" (GSI): each game reads a small
KeyValues config file from its own folder and then POSTs events to Clipz's local listener. Rocket League has a line in
its own settings that turns its Stats API on. Those files live
inside each game's install folder (on whichever Steam library or drive it was installed to), so finding the
right folder by hand is exactly the step people get wrong. Clipz reads Steam's library list, locates every
supported game, and creates, updates or repairs its config automatically.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import expand_path
from .detector import SteamApp, epic_games, steam_apps
from .games_live import profile_of, rocketleague
from .gamestate import generate_cs2_gsi_config, generate_dota2_gsi_config

FILENAME = "gamestate_integration_clipz.cfg"


@dataclass(frozen=True)
class GameIntegration:
    key: str
    name: str
    app_id: str
    install_dir: str  # folder under steamapps/common (used when no manifest is found)
    cfg_subdir: str  # relative to the game's install folder
    render: Callable[[str, int], str] | None  # the whole file, or None for a game whose own settings are changed
    note: str = ""  # something the user must do once that Clipz cannot do for them
    legacy_files: tuple[str, ...] = ()


INTEGRATIONS: tuple[GameIntegration, ...] = (
    GameIntegration(
        key="cs2",
        name="Counter-Strike 2",
        app_id="730",
        install_dir="Counter-Strike Global Offensive",
        cfg_subdir="game/csgo/cfg",
        render=generate_cs2_gsi_config,
        note="Restart CS2 once after the config is installed.",
        legacy_files=("gamestate_integration_cachyclip.cfg",),
    ),
    GameIntegration(
        key="dota2",
        name="Dota 2",
        app_id="570",
        install_dir="dota 2 beta",
        cfg_subdir="game/dota/cfg/gamestate_integration",
        render=generate_dota2_gsi_config,
        note="Add the launch option -gamestateintegration in Steam (right-click Dota 2, then Properties) and restart the game.",
    ),
    GameIntegration(
        key="rocketleague",
        name="Rocket League",
        app_id="252950",
        install_dir="rocketleague",
        cfg_subdir="TAGame/Config",
        render=None,
        note="Restart Rocket League once after it is set up.",
    ),
)


@dataclass
class IntegrationStatus:
    integration: GameIntegration
    install_path: Path | None  # the game's folder, if the game is installed
    cfg_file: Path | None
    state: str  # installed | outdated | missing | not_installed

    @property
    def found(self) -> bool:
        return self.install_path is not None

    @property
    def name(self) -> str:
        return self.integration.name


def _normalize(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def _locate(integration: GameIntegration, apps: list[SteamApp]) -> Path | None:
    """The game's install folder: from Steam's manifests first, then by the usual folder name in every library."""
    for app in apps:
        if app.app_id == integration.app_id and app.install_dir and app.path.is_dir():
            return app.path
    libraries = {app.library for app in apps}
    for library in libraries:
        candidate = library / "common" / integration.install_dir
        if candidate.is_dir():
            return candidate
    if integration.render is None:
        return next((game.folder for game in epic_games() if game.name == integration.name), None)
    return None


def detect(cfg: dict[str, Any] | None = None, apps: list[SteamApp] | None = None) -> list[IntegrationStatus]:
    """State of every supported game on this PC."""
    autoclip = (cfg or {}).get("autoclip", {})
    host = str(autoclip.get("gsi_host", "127.0.0.1"))
    port = int(autoclip.get("gsi_port", 7421))
    if apps is None:
        apps = steam_apps(extra=list(autoclip.get("extra_steam_libraries", []) or []))
    results: list[IntegrationStatus] = []
    for integration in INTEGRATIONS:
        profile = profile_of(integration.name)
        install_path = _locate(integration, apps) if profile and profile.here() else None
        if install_path is None and integration.key == "cs2":
            # A folder the user configured by hand (for example a Steam install Clipz cannot see).
            manual = autoclip.get("cs2_gsi_config_dir")
            if manual:
                folder = expand_path(str(manual))
                if folder.is_dir() and folder.name == "cfg":
                    install_path = folder.parents[2]
        if install_path is None:
            results.append(IntegrationStatus(integration, None, None, "not_installed"))
            continue
        if integration.render is None:
            folder = install_path / integration.cfg_subdir
            own = folder / "TAStatsAPI.ini"
            state = "installed" if rocketleague.installed(install_path) else "missing"
            file = own if own.is_file() else folder / "DefaultStatsAPI.ini"
            results.append(IntegrationStatus(integration, install_path, file, state))
            continue
        cfg_file = install_path / integration.cfg_subdir / FILENAME
        expected = _normalize(integration.render(host, port))
        if not cfg_file.is_file():
            state = "missing"
        else:
            try:
                state = "installed" if _normalize(cfg_file.read_text(encoding="utf-8", errors="ignore")) == expected else "outdated"
            except OSError:
                state = "outdated"
        results.append(IntegrationStatus(integration, install_path, cfg_file, state))
    return results


def install(status: IntegrationStatus, host: str = "127.0.0.1", port: int = 7421) -> Path:
    """Create or update one game's config file (and retire a duplicate left by an older version)."""
    if status.install_path is None or status.cfg_file is None:
        raise FileNotFoundError(f"{status.name} is not installed")
    if status.integration.render is None:
        status.cfg_file, status.state = rocketleague.install(status.install_path), "installed"
        return status.cfg_file
    folder = status.cfg_file.parent
    folder.mkdir(parents=True, exist_ok=True)
    status.cfg_file.write_text(status.integration.render(host, port), encoding="utf-8")
    for legacy in status.integration.legacy_files:
        (folder / legacy).unlink(missing_ok=True)
    status.state = "installed"
    return status.cfg_file


def ensure_all(cfg: dict[str, Any]) -> list[tuple[IntegrationStatus, Path]]:
    """Install or repair the config of every detected game. Returns what was written."""
    autoclip = cfg.get("autoclip", {})
    host = str(autoclip.get("gsi_host", "127.0.0.1"))
    port = int(autoclip.get("gsi_port", 7421))
    written: list[tuple[IntegrationStatus, Path]] = []
    for status in detect(cfg):
        if status.state in ("missing", "outdated"):
            try:
                written.append((status, install(status, host, port)))
            except OSError:
                continue  # read-only library or permissions: leave it, the UI shows the state
    return written


STATE_LABELS = {
    "installed": "Set up",
    "outdated": "Needs update",
    "missing": "Not set up",
    "not_installed": "Not installed",
}


def describe_path(path: Path | None) -> str:
    return os.fspath(path) if path else ""
