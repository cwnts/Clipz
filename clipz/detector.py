"""Active game and window detector for CachyOS (Wayland/Hyprland/KDE/Sway/X11 + Steam/Proton)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DetectedContext:
    game_name: str
    source: str  # steam | process | hyprland | sway | kde | x11 | fallback
    is_game: bool
    window_title: str = ""
    process_name: str = ""
    steam_app_id: str = ""


_NON_GAME_CLASSES = {
    "firefox",
    "chromium",
    "google-chrome",
    "brave-browser",
    "zen",
    "kitty",
    "alacritty",
    "wezterm",
    "konsole",
    "foot",
    "ghostty",
    "dolphin",
    "thunar",
    "nautilus",
    "code",
    "cursor",
    "discord",
    "vesktop",
    "spotify",
    "obsidian",
    "steam",
    "steamwebhelper",
    # Windows executables (without .exe)
    "explorer",
    "chrome",
    "msedge",
    "code",
    "windowsterminal",
    "cmd",
    "powershell",
    "pwsh",
    "devenv",
    "slack",
    "teams",
    "notepad",
    "taskmgr",
    "clipz",
    "clipz-app",
    "applicationframehost",
    "searchhost",
    "shellexperiencehost",
    "systemsettings",
    "textinputhost",
}


def _run_cmd(cmd: list[str], timeout: float = 1.5) -> str | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return None


@dataclass(frozen=True)
class SteamApp:
    app_id: str
    name: str
    install_dir: str  # folder name under steamapps/common
    library: Path  # the steamapps folder holding the manifest
    path: Path  # <library>/common/<install_dir>


_CS2_CFG_SUBPATH = Path("common") / "Counter-Strike Global Offensive" / "game" / "csgo" / "cfg"


def steam_root_candidates() -> list[Path]:
    """Folders that may be a Steam installation (each contains steamapps/)."""
    roots: list[Path] = []
    if sys.platform == "win32":
        try:
            import winreg

            for hive, key, value in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            ):
                try:
                    with winreg.OpenKey(hive, key) as handle:
                        roots.append(Path(str(winreg.QueryValueEx(handle, value)[0])))
                except OSError:
                    continue
        except ImportError:
            pass
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                roots.append(Path(os.environ[env]) / "Steam")
        roots.append(Path("C:/Program Files (x86)/Steam"))
    else:
        home = Path.home()
        roots += [
            home / ".local/share/Steam",
            home / ".steam/steam",
            home / ".steam/root",
            home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        ]
    return roots


def _steam_library_dirs(extra: list[str | Path] | None = None) -> list[Path]:
    """Every `steamapps` folder: each Steam install plus the libraries it lists, plus any extras."""
    dirs: list[Path] = []
    seen: set[Path] = set()

    def add(candidate: Path) -> Path | None:
        try:
            if not candidate.is_dir():
                return None
            resolved = candidate.resolve()
        except OSError:
            return None
        if resolved not in seen:
            seen.add(resolved)
            dirs.append(resolved)
        return resolved

    for root in steam_root_candidates():
        steamapps = add(root / "steamapps")
        if steamapps is None:
            continue
        vdf = steamapps / "libraryfolders.vdf"
        if vdf.is_file():
            try:
                text = vdf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for match in re.finditer(r'"path"\s+"([^"]+)"', text):
                add(Path(match.group(1).replace("\\\\", "/")) / "steamapps")
    for raw in extra or []:
        text = str(raw).strip()
        if not text:
            continue
        folder = Path(os.path.expandvars(text)).expanduser()
        add(folder if folder.name.lower() == "steamapps" else folder / "steamapps")
    return dirs


def steam_apps(extra: list[str | Path] | None = None, library_dirs: list[Path] | None = None) -> list[SteamApp]:
    """Installed Steam games, read from the appmanifest_*.acf files of every library."""
    apps: list[SteamApp] = []
    for library in library_dirs if library_dirs is not None else _steam_library_dirs(extra):
        try:
            manifests = sorted(library.glob("appmanifest_*.acf"))
        except OSError:
            continue
        for manifest in manifests:
            try:
                text = manifest.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            app_id = re.search(r'"appid"\s+"(\d+)"', text)
            name = re.search(r'"name"\s+"([^"]+)"', text)
            install = re.search(r'"installdir"\s+"([^"]+)"', text)
            if not app_id:
                continue
            install_dir = install.group(1) if install else ""
            apps.append(
                SteamApp(
                    app_id=app_id.group(1),
                    name=(name.group(1) if name else install_dir or f"SteamApp_{app_id.group(1)}").strip(),
                    install_dir=install_dir,
                    library=library,
                    path=library / "common" / install_dir,
                )
            )
    return apps


def find_cs2_cfg_dir(library_dirs: list[Path] | None = None) -> Path | None:
    """Locate Counter-Strike 2's cfg folder, preferring the Steam library that really has it installed."""
    libraries = library_dirs if library_dirs is not None else _steam_library_dirs()
    existing = [lib / _CS2_CFG_SUBPATH for lib in libraries if (lib / _CS2_CFG_SUBPATH).is_dir()]
    for candidate in existing:
        if (candidate.parents[3] / ".." / "appmanifest_730.acf").resolve().is_file():
            return candidate
    return existing[0] if existing else None


def lookup_steam_app_name(app_id: str, extra_dirs: list[Path] | None = None) -> str | None:
    """Resolve Steam AppID to its official title from local appmanifest_<id>.acf files."""
    if not app_id or not app_id.isdigit():
        return None
    for app in steam_apps(library_dirs=list(extra_dirs) if extra_dirs is not None else None):
        if app.app_id == app_id:
            return app.name
    return None


def _steam_app_for_path(image_path: str) -> SteamApp | None:
    """The installed Steam game that owns an executable path (Windows has no SteamAppId in the environment)."""
    if not image_path:
        return None
    lowered = os.path.normcase(os.path.normpath(image_path))
    for app in steam_apps():
        if not app.install_dir:
            continue
        base = os.path.normcase(os.path.normpath(str(app.path)))
        if lowered == base or lowered.startswith(base + os.sep):
            return app
    return None


def detect_running_steam_game(proc_root: Path = Path("/proc"), steam_dirs: list[Path] | None = None) -> DetectedContext | None:
    """The running Steam game: SteamAppId in /proc (Linux, native and Proton) or an exe under steamapps (Windows)."""
    if sys.platform == "win32":
        return _detect_running_steam_game_windows()
    return _detect_running_steam_game_proc(proc_root, steam_dirs)


def _detect_running_steam_game_windows() -> DetectedContext | None:
    from . import sysinfo

    apps = steam_apps()
    if not apps:
        return None
    bases = [(os.path.normcase(os.path.normpath(str(a.path))), a) for a in apps if a.install_dir]
    for pid in sysinfo.list_pids():
        image = sysinfo.process_image_path(pid)
        if not image:
            continue
        lowered = os.path.normcase(os.path.normpath(image))
        for base, app in bases:
            if lowered.startswith(base + os.sep):
                return DetectedContext(
                    game_name=app.name,
                    source="steam",
                    is_game=True,
                    process_name=Path(image).stem,
                    steam_app_id=app.app_id,
                )
    return None


def _detect_running_steam_game_proc(proc_root: Path, steam_dirs: list[Path] | None) -> DetectedContext | None:
    """Inspect /proc for processes with SteamAppId in environment (covers native & Proton games)."""
    if not proc_root.is_dir():
        return None
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return None

    for entry in entries:
        if not entry.name.isdigit():
            continue
        env_file = entry / "environ"
        comm_file = entry / "comm"
        try:
            raw_env = env_file.read_bytes()
        except OSError:
            continue
        if b"SteamAppId=" not in raw_env and b"STEAM_COMPAT_APP_ID=" not in raw_env:
            continue
        app_id = ""
        for item in raw_env.split(b"\x00"):
            if item.startswith(b"SteamAppId="):
                app_id = item.split(b"=", 1)[1].decode("utf-8", errors="ignore").strip()
                break
            if item.startswith(b"STEAM_COMPAT_APP_ID="):
                app_id = item.split(b"=", 1)[1].decode("utf-8", errors="ignore").strip()
        if not app_id or app_id == "0":
            continue
        try:
            proc_name = comm_file.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            proc_name = ""
        # Skip Steam launcher/overlay helper processes
        if proc_name.lower() in {"steam", "steamwebhelper", "reaper", "pressure-vessel", "srt-bwrap"}:
            continue
        game_name = lookup_steam_app_name(app_id, extra_dirs=steam_dirs)
        if not game_name:
            game_name = proc_name or f"SteamApp_{app_id}"
        return DetectedContext(
            game_name=game_name,
            source="steam",
            is_game=True,
            process_name=proc_name,
            steam_app_id=app_id,
        )
    return None


def _detect_hyprland_window() -> tuple[str, str] | None:
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return None
    out = _run_cmd(["hyprctl", "activewindow", "-j"])
    if not out:
        return None
    try:
        data = json.loads(out)
        title = str(data.get("title") or "").strip()
        wclass = str(data.get("class") or data.get("initialClass") or "").strip()
        if title or wclass:
            return wclass, title
    except json.JSONDecodeError:
        return None
    return None


def _detect_sway_window() -> tuple[str, str] | None:
    if not os.environ.get("SWAYSOCK"):
        return None
    out = _run_cmd(["swaymsg", "-t", "get_tree"])
    if not out:
        return None
    try:
        tree = json.loads(out)
    except json.JSONDecodeError:
        return None

    def _walk(node: dict[str, Any]) -> tuple[str, str] | None:
        if node.get("focused") and node.get("name"):
            app_id = str(node.get("app_id") or "")
            if not app_id and isinstance(node.get("window_properties"), dict):
                app_id = str(node["window_properties"].get("class") or "")
            return app_id, str(node.get("name") or "")
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            found = _walk(child)
            if found:
                return found
        return None

    return _walk(tree)


def _detect_kde_window() -> tuple[str, str] | None:
    # Works on KDE Plasma 6 Wayland/X11 if kdotool is installed
    wid = _run_cmd(["kdotool", "getactivewindow"])
    if not wid:
        return None
    title = _run_cmd(["kdotool", "getwindowname", wid]) or ""
    wclass = _run_cmd(["kdotool", "getwindowclassname", wid]) or ""
    if title or wclass:
        return wclass, title
    return None


def _detect_x11_window() -> tuple[str, str] | None:
    if not os.environ.get("DISPLAY"):
        return None
    title = _run_cmd(["xdotool", "getactivewindow", "getwindowname"])
    wclass = _run_cmd(["xdotool", "getactivewindow", "getwindowclassname"]) or ""
    if title or wclass:
        return wclass, title or ""
    return None


def _detect_windows_window() -> tuple[str, str] | None:
    from . import sysinfo

    focus = sysinfo.foreground_window()
    if focus is None:
        return None
    pid, title = focus
    image = sysinfo.process_image_path(pid)
    stem = Path(image).stem if image else ""
    return (stem, title) if (stem or title) else None


def _apply_alias(raw: str, aliases: dict[str, str]) -> str | None:
    key = raw.strip().lower()
    if not key:
        return None
    for alias_k, alias_v in aliases.items():
        if key == alias_k.lower():
            return alias_v
    return None


def detect_active_context(cfg: dict[str, Any]) -> DetectedContext:
    """Detect the currently running game or active window with CachyOS-first priority."""
    naming = cfg.get("naming", {})
    aliases: dict[str, str] = naming.get("game_aliases", {})
    fallback = str(naming.get("fallback_game_name", "Desktop"))

    # 1. Check active Steam / Proton game via /proc (works on every Wayland compositor & X11!)
    steam_ctx = detect_running_steam_game()
    if steam_ctx:
        aliased = _apply_alias(steam_ctx.process_name, aliases)
        if aliased and steam_ctx.game_name.startswith("SteamApp_"):
            return DetectedContext(
                game_name=aliased,
                source="steam",
                is_game=True,
                process_name=steam_ctx.process_name,
                steam_app_id=steam_ctx.steam_app_id,
            )
        return steam_ctx

    # 2. Check active compositor window (Hyprland -> Sway -> KDE -> X11)
    for source_name, fn in (
        ("hyprland", _detect_hyprland_window),
        ("sway", _detect_sway_window),
        ("kde", _detect_kde_window),
        ("x11", _detect_x11_window),
        ("windows", _detect_windows_window),
    ):
        result = fn()
        if not result:
            continue
        wclass, title = result
        aliased = _apply_alias(wclass, aliases) or _apply_alias(title, aliases)
        if aliased:
            return DetectedContext(
                game_name=aliased,
                source=source_name,
                is_game=True,
                window_title=title,
                process_name=wclass,
            )
        # Check Steam window class format like "steam_app_730"
        m = re.match(r"steam_app_(\d+)", wclass, re.IGNORECASE)
        if m:
            steam_name = lookup_steam_app_name(m.group(1)) or title or f"SteamApp_{m.group(1)}"
            return DetectedContext(
                game_name=steam_name,
                source=source_name,
                is_game=True,
                window_title=title,
                process_name=wclass,
                steam_app_id=m.group(1),
            )
        is_game = wclass.lower() not in _NON_GAME_CLASSES and bool(wclass or title)
        chosen_name = title or wclass or fallback
        return DetectedContext(
            game_name=chosen_name,
            source=source_name,
            is_game=is_game,
            window_title=title,
            process_name=wclass,
        )

    return DetectedContext(game_name=fallback, source="fallback", is_game=False)
