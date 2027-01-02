"""The Clipz settings: defaults for each system, the folders in use, and reading and writing config.toml."""

from __future__ import annotations

import copy
import os
import re
import tomllib
from pathlib import Path
from typing import Any

from .sysinfo import IS_MACOS, IS_WINDOWS

# Platform-specific default locations.
if IS_WINDOWS:
    _CLIPS_DEFAULT = "~/Videos/Clipz"
    _STAGING_DEFAULT = "%LOCALAPPDATA%/Clipz/staging"
    _MINECRAFT_LOG = "%APPDATA%/.minecraft/logs/latest.log"
    _CS2_DIR = "C:/Program Files (x86)/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo"
elif IS_MACOS:
    _CLIPS_DEFAULT = "~/Movies/Clipz"
    _STAGING_DEFAULT = "~/Library/Caches/Clipz/staging"  # Time Machine skips Caches, so it never backs up the buffer
    _MINECRAFT_LOG = "~/Library/Application Support/minecraft/logs/latest.log"
    _CS2_DIR = (
        "~/Library/Application Support/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo"
    )
else:
    _CLIPS_DEFAULT = "~/Videos/Clipz"
    _STAGING_DEFAULT = "~/.cache/clipz/staging"
    _MINECRAFT_LOG = "~/.minecraft/logs/latest.log"
    _CS2_DIR = "~/.local/share/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo"

# Portable Qt names: on a Mac "Meta" is the Control key, "Alt" is Option and "Ctrl" is Command. F-keys are no good there:
# without fn they are the volume and brightness keys, and Option with one of those opens System Settings in mid-game.
_SHORTCUTS = (
    {
        "save_clip": "Meta+Alt+S",
        "save_30s": "Meta+Alt+Shift+S",
        "screenshot": "Meta+Alt+P",
        "toggle_recording": "Meta+Alt+R",
        "bookmark": "Meta+Alt+B",
        "toggle_overlay": "Meta+Alt+O",
    }
    if IS_MACOS
    else {
        "save_clip": "Alt+F10",
        "save_30s": "Alt+F11",
        "screenshot": "Alt+F7",
        "toggle_recording": "Alt+F9",
        "bookmark": "Alt+F8",
        "toggle_overlay": "Alt+F6",
    }
)

DEFAULT_CONFIG: dict[str, Any] = {
    "shortcuts": {
        "global_enabled": False,
        **_SHORTCUTS,
        "open_settings": "Ctrl+,",
    },
    "ui": {
        "previews": True,  # clips play silently in the library, in place
        "animations": True,
        "autoplay_next": True,  # the player goes on to the next clip of the session
    },
    "overlay": {
        "show_game_hint": True,  # a short "press … to open Clipz" when a game starts
        "show_auto_clip_events": True,
        "corner": "top-right",  # where those messages appear
    },
    "general": {
        "clips_dir": _CLIPS_DEFAULT,
        "staging_dir": _STAGING_DEFAULT,
        "organize_by_game": True,
        "filename_template": "{game}_{trigger}_{date}_{time}",
        "notify": True,
        "max_storage_gb": 50.0,
        "auto_cleanup": True,
        "ui_host": "127.0.0.1",
        "ui_port": 7420,
        "autostart_replay": True,  # desktop app starts the replay buffer + auto-clipper on launch
        "close_to_tray": True,
        "start_minimized": False,
    },
    "recorder": {
        "capture_target": "screen",  # screen | portal | DP-1 | HDMI-A-1 | focused; macOS: screen (the main display) | 2 | 3
        "fps": 60,
        "resolution": "0x0",  # 0x0 = native resolution, or e.g. 1920x1080
        "container": "mp4",  # mp4 | mkv
        "gpu_eco_mode": "auto",  # auto | eco (at most ECO_FPS pictures a second) | quality
        "codec": "h264",  # h264 | hevc | av1 | auto
        "bitrate_mode": "cbr",  # cbr | qp | vbr | auto
        "quality": "20000",  # kbps for cbr, or medium/high/very_high/ultra for qp/vbr
        "replay_seconds": 60,
        "replay_storage": "ram",  # ram | disk
        "restart_replay_on_save": False,
        "capture_cursor": True,
        "restore_portal_session": True,
        "low_power_amd": False,
        "audio_tracks": ["default_output", "default_input"],
        "audio_codec": "aac",  # aac | opus
        "audio_bitrate_kbps": 160,
        "backend": "auto",  # auto | gsr (gpu-screen-recorder, Linux only) | ffmpeg (Clipz's own recording)
        "capture_method": "auto",  # Windows: auto | ddagrab | gdigrab; macOS: auto | screencapturekit | avfoundation
        "ffmpeg_encoder": "auto",  # auto picks the graphics card's encoder when it works, else x264
        "ffmpeg_input": "",  # advanced: custom ffmpeg video input, e.g. "-re -f lavfi -i testsrc=size=640x360:rate=30"
        "windows_system_audio": "auto",  # DirectShow loopback device name, "auto" or "none"
        "windows_mic_device": "",  # DirectShow microphone name (empty = no mic track)
        "mac_system_audio": "auto",  # auto (ScreenCaptureKit) | the name of a loopback device such as BlackHole
        "mac_mic_device": "default",  # default | a microphone's name
        "only_record_when_gaming": False,
        "game_poll_interval_sec": 3.0,
    },
    "autoclip": {
        "enabled": True,
        "seconds_before": 12,  # how much a clip shows before its first play …
        "post_event_delay_seconds": 4,  # … and after its last one
        "cooldown_seconds": 15,  # between two clips of log watchers and loud moments
        "games": {},  # what differs from the defaults in games_live, by game
        "gsi_enabled": True,
        "gsi_host": "127.0.0.1",
        "gsi_port": 7421,
        "gsi_min_multikill": 3,  # this and the next one are only read once, see _games_of_old_settings()
        "gsi_clip_bomb_defuse": True,
        "gsi_dota_min_kill_streak": 3,
        "cs2_gsi_config_dir": _CS2_DIR + "/cfg",
        "auto_install_game_configs": True,
        "extra_steam_libraries": [],
        "audio_spike_enabled": False,
        "audio_spike_label": "AudioSpike",
        "audio_spike_threshold_db": -6.0,
        "audio_spike_duration_ms": 250,
        "audio_spike_source": "@DEFAULT_AUDIO_SOURCE@",
        "log_watchers": [
            {
                "name": "Counter-Strike 2 Console",
                "game": "Counter-Strike 2",
                "path": _CS2_DIR + "/console.log",
                "enabled": False,
                "rules": [
                    {"label": "Ace", "pattern": r"ACE!|scored an ace"},
                    {"label": "Clutch", "pattern": r"clutched the round"},
                ],
            },
            {
                "name": "Minecraft Latest Log",
                "game": "Minecraft",
                "path": _MINECRAFT_LOG,
                "enabled": True,
                "rules": [
                    {"label": "Advancement", "pattern": r"has made the advancement \[.+\]"},
                    {"label": "Challenge", "pattern": r"has completed the challenge \[.+\]"},
                ],
            },
        ],
    },
    "naming": {
        "date_format": "%Y-%m-%d",
        "time_format": "%H-%M-%S",
        "fallback_game_name": "Desktop",
        "game_aliases": {
            "cs2": "Counter-Strike 2",
            "dota2": "Dota 2",
            "hl2_linux": "Team Fortress 2",
            "tf_linux64": "Team Fortress 2",
            "eldenring.exe": "Elden Ring",
            "r5apex.exe": "Apex Legends",
            "overwatch.exe": "Overwatch 2",
            "valheim.x86_64": "Valheim",
            "javaw": "Minecraft",
            "java": "Minecraft",
        },
    },
}


def _win_base(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or (Path.home() / fallback))


def config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return _migrate_legacy_dir(Path(xdg) / "clipz")
    if IS_WINDOWS:
        return _win_base("APPDATA", "AppData/Roaming") / "Clipz"
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / "Clipz"
    return _migrate_legacy_dir(Path.home() / ".config" / "clipz")


def data_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return _migrate_legacy_dir(Path(xdg) / "clipz")
    if IS_WINDOWS:
        return _win_base("LOCALAPPDATA", "AppData/Local") / "Clipz" / "data"
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / "Clipz" / "data"
    return _migrate_legacy_dir(Path.home() / ".local" / "share" / "clipz")


def cache_dir() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return _migrate_legacy_dir(Path(xdg) / "clipz")
    if IS_WINDOWS:
        return _win_base("LOCALAPPDATA", "AppData/Local") / "Clipz" / "cache"
    if IS_MACOS:
        return Path.home() / "Library" / "Caches" / "Clipz"
    return _migrate_legacy_dir(Path.home() / ".cache" / "clipz")


def runtime_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return _migrate_legacy_dir(Path(xdg) / "clipz")
    if IS_WINDOWS:
        return _win_base("LOCALAPPDATA", "AppData/Local") / "Clipz" / "run"
    if IS_MACOS:
        # Not in Caches: cleaning tools empty that folder, and the running recorder would lose touch with the app.
        return Path.home() / "Library" / "Application Support" / "Clipz" / "run"
    return cache_dir() / "run"


def _migrate_legacy_dir(target: Path) -> Path:
    legacy = target.with_name("cachyclip")
    if not target.exists() and legacy.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            legacy.rename(target)
        except OSError as exc:
            raise OSError(f"Unable to migrate existing CachyClip data from {legacy} to {target}") from exc
    return target


def config_path() -> Path:
    override = os.environ.get("CLIPZ_CONFIG") or os.environ.get("CACHYCLIP_CONFIG")
    if override:
        return Path(override).expanduser()
    return config_dir() / "config.toml"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def _toml_escape(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return re.sub(r"[\x00-\x1f\x7f]", lambda found: f"\\u{ord(found.group()):04x}", escaped)


def _toml_key(name: str) -> str:
    return name if re.fullmatch(r"\w+", name, re.ASCII) else f'"{_toml_escape(name)}"'


def _format_toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return f'"{_toml_escape(value)}"'
    if isinstance(value, list):
        items = ", ".join(_format_toml_value(item) for item in value)
        return f"[{items}]"
    if isinstance(value, dict):
        pairs = ", ".join(f'"{_toml_escape(str(k))}" = {_format_toml_value(v)}' for k, v in value.items())
        return "{" + pairs + "}"
    raise TypeError(f"Unsupported TOML value type: {type(value).__name__}")


def dumps_toml(cfg: dict[str, Any]) -> str:
    """Serialize configuration dictionary to valid TOML using pure Python stdlib."""
    lines: list[str] = ["# Clipz settings. The app and the background recorder both read this file.\n"]
    for section, content in cfg.items():
        if not isinstance(content, dict):
            lines.append(f"{section} = {_format_toml_value(content)}")
            continue
        lines.append(f"[{section}]")
        nested_dicts: list[tuple[str, dict[str, Any]]] = []
        array_of_tables: list[tuple[str, list[dict[str, Any]]]] = []
        for k, v in content.items():
            if isinstance(v, dict):
                nested_dicts.append((k, v))
            elif isinstance(v, list) and v and all(isinstance(i, dict) for i in v):
                array_of_tables.append((k, v))
            else:
                lines.append(f"{k} = {_format_toml_value(v)}")
        for sub_k, sub_v in nested_dicts:
            lines.append(f"\n[{section}.{sub_k}]")
            for kk, vv in sub_v.items():
                lines.append(f"{_toml_key(kk)} = {_format_toml_value(vv)}")
        for arr_k, arr_items in array_of_tables:
            for item in arr_items:
                lines.append(f"\n[[{section}.{arr_k}]]")
                sub_lists: list[tuple[str, list[dict[str, Any]]]] = []
                for ik, iv in item.items():
                    if isinstance(iv, list) and iv and all(isinstance(x, dict) for x in iv):
                        sub_lists.append((ik, iv))
                    else:
                        lines.append(f"{ik} = {_format_toml_value(iv)}")
                for sl_k, sl_items in sub_lists:
                    for sl_item in sl_items:
                        lines.append(f"\n[[{section}.{arr_k}.{sl_k}]]")
                        for sk, sv in sl_item.items():
                            lines.append(f"{sk} = {_format_toml_value(sv)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _games_of_old_settings(autoclip: dict[str, Any]) -> dict[str, Any]:
    """What the player had chosen before every game got settings of its own, as such settings."""

    def number(key: str) -> int:
        try:
            return int(autoclip[key])
        except (TypeError, ValueError):
            return 3

    fewest, streak = number("gsi_min_multikill"), number("gsi_dota_min_kill_streak")
    counter_strike: dict[str, bool] = {"double": True} if fewest <= 2 else {}
    counter_strike |= {key: False for key, kills in (("triple", 3), ("quad", 4), ("ace", 5)) if kills < fewest}
    if not autoclip["gsi_clip_bomb_defuse"]:
        counter_strike["defuse"] = False
    games = {"Counter-Strike 2": counter_strike, "Dota 2": {"kill": True} if streak <= 2 else {}}
    return {game: {"plays": plays} for game, plays in games.items() if plays}


ECO_FPS = 30


def recorded_fps(rec: dict[str, Any]) -> int:
    """Pictures per second that are really recorded. Fewer of them is what spares every graphics card."""
    fps = int(rec.get("fps", 60))
    return min(fps, ECO_FPS) if rec.get("gpu_eco_mode") == "eco" else fps


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load configuration merged with defaults; creates default file if absent."""
    target = path or config_path()
    if not target.exists():
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        save_config(cfg, target)
        return cfg
    with target.open("rb") as fh:
        raw = tomllib.load(fh)
    if isinstance(raw.get("autoclip"), bool):
        raw["autoclip"] = {"enabled": raw["autoclip"]}
    for section, default in DEFAULT_CONFIG.items():
        if isinstance(default, dict) and section in raw and not isinstance(raw[section], dict):
            del raw[section]
    cfg = _deep_merge(DEFAULT_CONFIG, raw)
    if "games" not in raw.get("autoclip", {}):
        cfg["autoclip"]["games"] = _games_of_old_settings(cfg["autoclip"])
    general = raw.get("general", {})
    migrated = False
    if isinstance(general, dict) and general.get("clips_dir") == "~/Videos/CachyClip":
        old_clips = expand_path("~/Videos/CachyClip")
        new_clips = expand_path("~/Videos/Clipz")
        if not old_clips.exists() or not new_clips.exists():
            if old_clips.exists():
                old_clips.rename(new_clips)
            cfg["general"]["clips_dir"] = "~/Videos/Clipz"
            migrated = True
    if isinstance(general, dict) and general.get("staging_dir") == "~/.cache/cachyclip/staging":
        cfg["general"]["staging_dir"] = DEFAULT_CONFIG["general"]["staging_dir"]
        migrated = True
    if migrated:
        save_config(cfg, target)
    return cfg


def save_config(cfg: dict[str, Any], path: Path | None = None) -> Path:
    """Persist configuration to TOML atomically."""
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".toml.tmp")
    tmp.write_text(dumps_toml(cfg), encoding="utf-8")
    tmp.replace(target)
    return target


def expand_path(raw: str) -> Path:
    return Path(os.path.expandvars(raw)).expanduser()
