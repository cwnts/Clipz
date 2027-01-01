"""Finds the game being played, on Linux (native, Steam, Proton and Wine), macOS and Windows.

Running programs tell most of it: Steam says which game a process belongs to, other games are known by their program or
by the folder their launcher keeps them in. Only without such a program does the window in front have to do.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import macos, sysinfo
from .games import canonical_game, game_of_program
from .games_live import profile_of
from .games_live.base import RunningGame


@dataclass(frozen=True)
class DetectedContext:
    game_name: str
    source: str  # steam | process | window | macos | fallback
    is_game: bool
    window_title: str = ""
    process_name: str = ""
    steam_app_id: str = ""


@dataclass(frozen=True)
class PlayedGame:
    """A game that is running."""

    name: str  # the name that folders, clips and settings use
    pid: int = 0
    program: str = ""  # "cs2" or "RocketLeague.exe"
    path: str = ""  # where that program is, also for a Windows game under Wine or Proton
    steam_app_id: str = ""
    folder: Path | None = None  # where the game is installed, as far as that is known
    certain: bool = True  # False when all that is known is a window in front that belongs to no well-known app


# Programs that fill the screen without being a game, in lower case and without ".exe".
_NON_GAME_CLASSES = {
    # Browsers
    "arc", "brave", "brave-browser", "chrome", "chromium", "firefox", "google-chrome", "librewolf", "msedge", "opera",
    "vivaldi", "zen",
    # Video, slides and remote screens
    "applicationframehost", "mpc-hc64", "mpv", "mstsc", "plex", "potplayermini64", "powerpnt", "vlc", "vmware",
    "virtualboxvm", "wmplayer",
    # Terminals and editors
    "alacritty", "cmd", "code", "cursor", "devenv", "foot", "ghostty", "kitty", "konsole", "notepad", "openconsole",
    "powershell", "pwsh", "wezterm", "windowsterminal",
    # The desktop and what runs on it all day
    "clipz", "clipz-app", "discord", "dolphin", "explorer", "lockapp", "logonui", "nautilus", "obs", "obs64", "obsidian",
    "searchhost", "shellexperiencehost", "slack", "snippingtool", "spotify", "steam", "steamwebhelper", "systemsettings",
    "taskmgr", "teams", "textinputhost", "thunar", "vesktop",
}  # fmt: skip

# Mac apps say what they are in their bundle, and these say "game" although they only start some.
_MAC_LAUNCHERS = {
    "battle.net", "crossover", "epic games launcher", "gog galaxy", "heroic", "minecraft launcher", "prism launcher",
    "riot client", "steam", "steam helper", "whisky",
}  # fmt: skip

# Things people have in their Steam library that are no games: Wallpaper Engine, SteamVR, OBS Studio, Lossless Scaling,
# Blender and Soundpad. Spacewar (480) is what other launchers pretend to be to get the Steam overlay.
_NOT_STEAM_GAMES = {"0", "431960", "250820", "1905180", "993090", "365670", "629520", "480"}

# What Steam and Proton start around a game. All of it carries the game's Steam ID too.
_STEAM_HELPER = re.compile(
    r"steam(\.exe|webhelper|service\.exe|-launch-wrapper|-runtime.*)?|reaper|gameoverlayui.*|fossilize_replay|proton"
    r"|python[\d.]*|(ba|da|z|fi)?sh|env|tee|sleep|bwrap|(srt|pv)-.*|pressure-vessel.*|wineserver.*|tabtip\.exe|xalia\.exe"
    r"|gamescope.*|gamemoderun|mangohud",
    re.IGNORECASE,
)

# These launchers give every game a folder that is named after it. Riot is missing, because its clients live there too.
_GAME_FOLDER = re.compile(
    r"[\\/](?:Epic Games|XboxGames|EA Games|Ubisoft Game Launcher[\\/]games|GOG Games|GOG Galaxy[\\/]Games|Games[\\/]Heroic)"
    r"[\\/]([^\\/]+)[\\/]",
    re.IGNORECASE,
)
_NOT_GAME_FOLDERS = re.compile(r"launcher|epic online services|directxredist|prefixes|ue_[\d.]+", re.IGNORECASE)


# What else Steam lists as installed. Nobody plays it.
_STEAM_TOOL = re.compile(
    r"proton( \d| -|-| experimental| hotfix| next| easyanticheat| battleye).*|steam linux runtime.*|steamworks.*|steamvr.*"
    r"|.*\b(dedicated server|sdk|soundtrack|benchmark|redistributables?|(authoring|editing|modding|workshop) tools?)\b.*",
    re.IGNORECASE,
)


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
    elif sysinfo.IS_MACOS:
        support = Path.home() / "Library" / "Application Support"
        roots.append(support / "Steam")
        # Windows games that run through CrossOver have a Steam of their own in every bottle.
        roots += sorted((support / "CrossOver" / "Bottles").glob("*/drive_c/Program Files (x86)/Steam"))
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


def _comparable(path: str) -> str:
    """A path to compare with others. Neither Windows nor macOS tells upper case from lower case."""
    normal = os.path.normcase(os.path.normpath(path))
    return normal.lower() if sysinfo.IS_MACOS else normal


def _steam_folders(apps: list[SteamApp]) -> list[tuple[str, SteamApp]]:
    """Every installed Steam game with the folder that its programs start from."""
    return [(_comparable(str(app.path)) + os.sep, app) for app in apps if app.install_dir]


def _steam_app_for_path(image_path: str, folders: list[tuple[str, SteamApp]] | None = None) -> SteamApp | None:
    """The installed Steam game that owns a program (only Linux shows us the Steam ID in the environment)."""
    wanted = _comparable(image_path) if image_path else ""
    for folder, app in _steam_folders(steam_apps()) if folders is None else folders:
        if wanted.startswith(folder):
            return app
    return None


class GameWatcher:
    """Tells which game is being played, as often as you like.

    A process is looked at closely only while it is new, so asking every few seconds costs next to nothing.
    """

    _LOOKS = 4  # a launcher turns into the game it starts without a new process ID, so one look is not enough
    _FRESH = 60.0  # after this many seconds the Steam library is read and every process is looked at again
    _GUESS_EVERY = 9.0  # asking for the window in front starts another program on Linux and macOS

    def __init__(self, cfg: dict[str, Any], *, proc_root: Path = Path("/proc"), steam_dirs: list[Path] | None = None) -> None:
        self._cfg = cfg
        self._aliases: dict[str, str] = cfg.get("naming", {}).get("game_aliases", {})
        self._proc_root = proc_root
        self._steam_dirs = steam_dirs
        self._steam: dict[str, SteamApp] = {}
        self._folders: list[tuple[str, SteamApp]] = []
        self._looks: dict[int, int] = {}
        self._games: dict[int, PlayedGame] = {}
        self._fresh_until = float("-inf")
        self._guess: PlayedGame | None = None
        self._next_guess = float("-inf")
        self._playing: RunningGame | None = None

    def playing(self) -> RunningGame | None:
        """The same as current(), with one process and one beginning for as long as the game runs."""
        game, before = self.current(), self._playing
        if game is None:
            self._playing = None
        elif before is None or before.name != game.name:
            self._playing = RunningGame(game.name, game.pid, game.steam_app_id, game.folder)
        elif before.pid not in self._games and before.pid != game.pid:  # it has started again, or left its launcher behind
            self._playing = RunningGame(game.name, game.pid, game.steam_app_id, game.folder, before.since)
        return self._playing

    def current(self) -> PlayedGame | None:
        """The game being played, or what the window in front looks like if no known game is running."""
        game = self.running()
        now = time.monotonic()
        if game is not None:
            self._next_guess = now
        elif now >= self._next_guess:
            self._next_guess = now + self._GUESS_EVERY
            window = _window_context(self._cfg)
            name = canonical_game(window.game_name)
            self._guess = PlayedGame(name, program=window.process_name, certain=False) if window.is_game and name else None
        return game or self._guess

    def running(self) -> PlayedGame | None:
        """The known game that is running. Of several it is the one in front, or else the newest."""
        now = time.monotonic()
        if now >= self._fresh_until:
            self._fresh_until = now + self._FRESH
            extra = self._cfg.get("autoclip", {}).get("extra_steam_libraries")
            apps = [app for app in steam_apps(extra, self._steam_dirs) if app.app_id not in _NOT_STEAM_GAMES]
            self._steam = {app.app_id: app for app in apps}
            self._folders = [] if sysinfo.IS_LINUX else _steam_folders(apps)
            self._looks = {}
        looks, games_before = self._looks, self._games
        self._looks, self._games = {}, {}
        for pid in sorted(self._pids()):
            seen = looks.get(pid, 0)
            self._looks[pid] = seen + 1
            if seen < self._LOOKS or pid in games_before:
                game = self._look_at(pid)
                if game is not None:
                    self._games[pid] = game
        games = list(self._games.values())
        if len({game.name for game in games}) > 1:
            return self._in_front() or games[-1]
        return games[-1] if games else None

    def _pids(self) -> list[int]:
        if not sysinfo.IS_LINUX:
            return sysinfo.list_pids()
        try:
            return [int(name) for name in os.listdir(self._proc_root) if name.isdigit()]
        except OSError:
            return []

    def _look_at(self, pid: int) -> PlayedGame | None:
        """The game that a process belongs to."""
        if sysinfo.IS_LINUX:
            entry = self._proc_root / str(pid)
            try:
                environment = (entry / "environ").read_bytes()
            except OSError:
                return None  # it belongs to another user or has just ended
            app_id, path = _steam_id(environment), _linux_program_path(entry, environment)
            program = _file_name(path) or _read_line(entry / "comm")
            if app_id and (_STEAM_HELPER.fullmatch(program) or "/windows/" in path.lower()):
                return None
            app = self._steam.get(app_id)
        else:
            path = sysinfo.process_image_path(pid)
            program = _file_name(path)
            app = _steam_app_for_path(path, self._folders)
            app_id = app.app_id if app else ""
        name = (app.name if app else "") or self._name_by_program(pid, program, path) or (app_id and (program or f"SteamApp_{app_id}"))
        if not name:
            return None
        return PlayedGame(canonical_game(name), pid, program, path, app_id, app.path if app else _folder_of(path))

    def _name_by_program(self, pid: int, program: str, path: str) -> str:
        stem = re.sub(r"\.exe$", "", program.lower())
        if stem in ("java", "javaw"):  # any Java program, unless its folder or its command line says Minecraft
            said = " ".join([path, *(sysinfo.process_argv(pid) or [])]).lower()
            return "Minecraft" if re.search(r"minecraft(?!_server)", said) and "nogui" not in said else ""
        if stem in _NON_GAME_CLASSES:
            return ""
        name = _apply_alias(program, self._aliases) or _apply_alias(stem, self._aliases) or game_of_program(program)
        if name:
            return name
        folder = _GAME_FOLDER.search(path)
        if folder and not _NOT_GAME_FOLDERS.search(folder.group(1)):
            return folder.group(1)
        if sysinfo.IS_MACOS and ".app/" in path and not path.startswith("/System/"):
            bundle = macos.app_bundle(path)
            if bundle and _is_mac_game(bundle):
                return bundle.name
        return ""

    def _in_front(self) -> PlayedGame | None:
        if not sysinfo.IS_LINUX:
            focus = sysinfo.foreground_window()
            return self._games.get(focus[0]) if focus else None
        window = _front_window()
        for game in self._games.values() if window else ():
            if window.program.lower() in (game.program.lower(), f"steam_app_{game.steam_app_id}"):
                return game
        return None


def _folder_of(path: str) -> Path | None:
    """Where a game is that no Steam library knows: the folder that its launcher made for it, or that of its program."""
    made = _GAME_FOLDER.search(path)
    return Path(path[: made.end() - 1]) if made else Path(path).parent if path else None


def _steam_id(environment: bytes) -> str:
    """The Steam ID in a process's environment, or "". Games that were only added to Steam by hand have the ID 0."""
    found = dict(re.findall(rb"(?:^|\0)(SteamAppId|STEAM_COMPAT_APP_ID)=(\d+)", environment))
    app_id = (found.get(b"SteamAppId") or found.get(b"STEAM_COMPAT_APP_ID") or b"").decode()
    return "" if app_id in _NOT_STEAM_GAMES else app_id


def _linux_program_path(entry: Path, environment: bytes) -> str:
    """The program of a Linux process. Under Wine and Proton that is the Windows program in its command line."""
    try:
        native = os.readlink(entry / "exe")
    except OSError:
        native = ""
    if native and not _file_name(native).startswith("wine"):
        return native
    try:
        arguments = os.fsdecode((entry / "cmdline").read_bytes()).split("\0")
    except OSError:
        return native
    for argument in arguments:
        drive = re.match(r"([A-Za-z]):[\\/]", argument)
        if drive is None:
            continue
        rest = argument[3:].replace("\\", "/")
        if drive.group(1).lower() == "z":
            return "/" + rest
        prefix = re.search(rb"(?:^|\0)WINEPREFIX=([^\0]+)", environment)
        folder = Path(os.fsdecode(prefix.group(1))) if prefix else Path("/")
        return str(folder / "dosdevices" / f"{drive.group(1).lower()}:" / rest)
    return native


def _file_name(path: str) -> str:
    return re.split(r"[\\/]", path)[-1]


def _read_line(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


_watcher: tuple[str, GameWatcher] | None = None


def running_game(cfg: dict[str, Any]) -> RunningGame | None:
    """The game that is being played right now, of several the one in front. Costs next to nothing every few seconds."""
    global _watcher
    aliases, libraries = cfg.get("naming", {}).get("game_aliases"), cfg.get("autoclip", {}).get("extra_steam_libraries")
    settings = json.dumps([aliases, libraries], default=str)
    if _watcher is None or _watcher[0] != settings:
        _watcher = settings, GameWatcher(cfg)
    return _watcher[1].playing()


def detect_running_steam_game(proc_root: Path = Path("/proc"), steam_dirs: list[Path] | None = None) -> DetectedContext | None:
    """The running Steam game, if there is one."""
    game = GameWatcher({}, proc_root=proc_root, steam_dirs=steam_dirs).running()
    return _context_of_game(game) if game and game.steam_app_id else None


def _context_of_game(game: PlayedGame) -> DetectedContext:
    return DetectedContext(
        game_name=game.name,
        source="steam" if game.steam_app_id else "process",
        is_game=True,
        process_name=game.program,
        steam_app_id=game.steam_app_id,
    )


@dataclass(frozen=True)
class _Window:
    """The window in front."""

    program: str  # its class on Linux, the name of its program on Windows
    title: str
    fullscreen: bool = False


def _detect_hyprland_window() -> _Window | None:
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
            return _Window(wclass, title, bool(data.get("fullscreen")))
    except json.JSONDecodeError:
        return None
    return None


def _detect_sway_window() -> _Window | None:
    if not os.environ.get("SWAYSOCK"):
        return None
    out = _run_cmd(["swaymsg", "-t", "get_tree"])
    if not out:
        return None
    try:
        tree = json.loads(out)
    except json.JSONDecodeError:
        return None

    def _walk(node: dict[str, Any]) -> _Window | None:
        if node.get("focused") and node.get("name"):
            app_id = str(node.get("app_id") or "")
            if not app_id and isinstance(node.get("window_properties"), dict):
                app_id = str(node["window_properties"].get("class") or "")
            return _Window(app_id, str(node.get("name") or ""), bool(node.get("fullscreen_mode")))
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            found = _walk(child)
            if found:
                return found
        return None

    return _walk(tree)


def _detect_kde_window() -> _Window | None:
    # Works on KDE Plasma 6 Wayland/X11 if kdotool is installed
    wid = _run_cmd(["kdotool", "getactivewindow"])
    if not wid:
        return None
    title = _run_cmd(["kdotool", "getwindowname", wid]) or ""
    wclass = _run_cmd(["kdotool", "getwindowclassname", wid]) or ""
    if title or wclass:
        return _Window(wclass, title)
    return None


_X11_LOCK = threading.Lock()


@ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
def _ignore_x_error(_display: int, _event: int) -> int:
    # A window can disappear between reading _NET_ACTIVE_WINDOW and reading its properties.
    return 0


def _detect_x11_ctypes_window() -> _Window | None:
    """Read EWMH properties directly when xdotool isn't installed."""
    if not os.environ.get("DISPLAY"):
        return None
    try:
        x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        ptr, ulong, integer = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
        x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [ctypes.c_char_p], ptr
        x.XDefaultRootWindow.argtypes, x.XDefaultRootWindow.restype = [ptr], ulong
        x.XInternAtom.argtypes, x.XInternAtom.restype = [ptr, ctypes.c_char_p, integer], ulong
        x.XGetWindowProperty.argtypes = [
            ptr, ulong, ulong, ctypes.c_long, ctypes.c_long, integer, ulong, ctypes.POINTER(ulong),
            ctypes.POINTER(integer), ctypes.POINTER(ulong), ctypes.POINTER(ulong), ctypes.POINTER(ptr),
        ]
        x.XFree.argtypes = [ptr]
        x.XCloseDisplay.argtypes = [ptr]
        x.XSetErrorHandler.argtypes, x.XSetErrorHandler.restype = [ptr], ptr

        def atom(name: bytes) -> int:
            return x.XInternAtom(display, name, 0)

        def read(window: int, name: bytes, bits: int = 8) -> bytes | tuple[int, ...]:
            kind, fmt, count, after, data = ulong(), integer(), ulong(), ulong(), ptr()
            status = x.XGetWindowProperty(
                display, window, atom(name), 0, 4096, 0, 0, ctypes.byref(kind), ctypes.byref(fmt),
                ctypes.byref(count), ctypes.byref(after), ctypes.byref(data),
            )
            try:
                if status or not data or fmt.value != bits:
                    return b"" if bits == 8 else ()
                if bits == 8:
                    return ctypes.string_at(data, count.value)
                # Xlib expands 32-bit wire values to native longs on 64-bit hosts.
                return tuple(ctypes.cast(data, ctypes.POINTER(ulong))[:count.value])
            finally:
                if data:
                    x.XFree(data)

        # Xlib's error handler is process-wide. Serialize these short reads and restore it even on failure.
        with _X11_LOCK:
            display = x.XOpenDisplay(None)
            if not display:
                return None
            try:
                previous = x.XSetErrorHandler(_ignore_x_error)
                try:
                    active = read(x.XDefaultRootWindow(display), b"_NET_ACTIVE_WINDOW", 32)
                    if not active or not active[0]:
                        return None
                    window = active[0]
                    title = read(window, b"_NET_WM_NAME") or read(window, b"WM_NAME")
                    classes = read(window, b"WM_CLASS").rstrip(b"\0").split(b"\0")
                    program = classes[-1].decode("utf-8", "replace")
                    fullscreen = atom(b"_NET_WM_STATE_FULLSCREEN") in read(window, b"_NET_WM_STATE", 32)
                    if program or title:
                        return _Window(program, title.rstrip(b"\0").decode("utf-8", "replace"), fullscreen)
                finally:
                    x.XSetErrorHandler(previous)
            finally:
                x.XCloseDisplay(display)
    except (OSError, AttributeError, TypeError, ValueError, ctypes.ArgumentError):
        return None
    return None


def _detect_x11_window() -> _Window | None:
    if not os.environ.get("DISPLAY"):
        return None
    if not shutil.which("xdotool"):
        return _detect_x11_ctypes_window()
    title = _run_cmd(["xdotool", "getactivewindow", "getwindowname"])
    wclass = _run_cmd(["xdotool", "getactivewindow", "getwindowclassname"]) or ""
    if title or wclass:
        return _Window(wclass, title or "")
    return None


def _is_mac_game(bundle: macos.AppBundle) -> bool:
    return bundle.is_game and bundle.name.lower() not in _MAC_LAUNCHERS and not bundle.bundle_id.startswith("com.apple.")


def _detect_mac_game(aliases: dict[str, str]) -> DetectedContext | None:
    """The app in front on macOS, if it is a game."""
    front = macos.front_app()
    if front is None:
        return None
    pid, shown_name = front
    image = macos.process_path(pid)
    program = Path(image).name
    # Windows games run inside CrossOver's or Wine's own loader, which says nothing about them.
    wine = "wine" in program.lower()
    bundle = None if wine else macos.app_bundle(image)
    name = (bundle.name if bundle else "") or re.sub(r"\.exe$", "", shown_name or program, flags=re.IGNORECASE)
    names = (program, shown_name, name)
    known = next((found for text in names if (found := _apply_alias(text, aliases) or game_of_program(text))), None)
    is_game = _is_mac_game(bundle) if bundle else wine and name.lower() not in _NON_GAME_CLASSES | _MAC_LAUNCHERS
    if not known and not (name and is_game):
        return None
    return DetectedContext(game_name=known or name, source="macos", is_game=True, process_name=program)


def _detect_windows_window() -> _Window | None:
    focus = sysinfo.foreground_window()
    if focus is None:
        return None
    pid, title = focus
    image = sysinfo.process_image_path(pid)
    stem = Path(image).stem if image else ""
    return _Window(stem, title, sysinfo.foreground_is_fullscreen()) if (stem or title) else None


def _apply_alias(raw: str, aliases: dict[str, str]) -> str | None:
    key = raw.strip().lower()
    if not key:
        return None
    for alias_k, alias_v in aliases.items():
        if key == alias_k.lower():
            return alias_v
    return None


def detect_active_context(cfg: dict[str, Any]) -> DetectedContext:
    """The game that is running or, without one, the window or app in front."""
    context = _detect_context(cfg)
    return replace(context, game_name=canonical_game(context.game_name))


def _detect_context(cfg: dict[str, Any]) -> DetectedContext:
    game = GameWatcher(cfg).running()
    return _context_of_game(game) if game else _window_context(cfg)


def _front_window() -> _Window | None:
    """The window in front on Linux and Windows."""
    for look in (_detect_hyprland_window, _detect_sway_window, _detect_kde_window, _detect_x11_window, _detect_windows_window):
        found = look()
        if found:
            return found
    return None


def _window_context(cfg: dict[str, Any]) -> DetectedContext:
    """The game that the window in front is. Any other window is just the desktop, whatever its title says."""
    naming = cfg.get("naming", {})
    aliases: dict[str, str] = naming.get("game_aliases", {})
    desktop = DetectedContext(game_name=str(naming.get("fallback_game_name", "Desktop")), source="fallback", is_game=False)
    if sysinfo.IS_MACOS:
        return _detect_mac_game(aliases) or desktop
    window = _front_window()
    if window is None:
        return desktop
    app_id = ""
    name = _apply_alias(window.program, aliases) or _apply_alias(window.title, aliases) or game_of_program(window.program)
    steam_class = re.match(r"steam_app_([1-9]\d*)", window.program, re.IGNORECASE)
    if not name and steam_class and steam_class.group(1) not in _NOT_STEAM_GAMES:
        app_id = steam_class.group(1)
        name = lookup_steam_app_name(app_id) or window.title or f"SteamApp_{app_id}"
    if not name and window.fullscreen and window.program.lower() not in _NON_GAME_CLASSES:
        # The title of a console window is the path of what runs in it.
        name = window.program if re.search(r"[\\/]", window.title) else window.title or window.program
    if not name:
        return desktop
    return DetectedContext(name, "window", True, window.title, window.program, app_id)


# ------------------------------------------------------------------ what could be played


@dataclass(frozen=True)
class InstalledGame:
    """A game on this computer, wherever it was bought."""

    name: str  # as canonical_game() spells it
    app_id: str = ""  # on Steam
    folder: Path | None = None


# How the other stores list their games for uninstalling: Ubisoft Connect, Riot, GOG, Battle.net, EA and Rockstar.
_OTHER_STORE = re.compile(
    r"^(uplay install \d+|riot game .+|\d+_is1)$|--uid=(?!battle\.net)|eainstaller|-uninstall=\w", re.IGNORECASE | re.MULTILINE
)


def games_on_this_computer(cfg: dict[str, Any]) -> list[InstalledGame]:
    """Every game that is installed, by name. This reads many small files, so it is nothing for the main thread."""
    apps = steam_apps(cfg.get("autoclip", {}).get("extra_steam_libraries"))
    found = [
        InstalledGame(canonical_game(app.name), app.app_id, app.path)
        for app in apps
        if app.app_id not in _NOT_STEAM_GAMES and not _STEAM_TOOL.fullmatch(app.name)
    ]
    found += epic_games()
    if sysinfo.IS_WINDOWS:
        found += _games_in_the_registry() + _xbox_games()
    if sysinfo.IS_MACOS:
        found += _mac_games()
    found += _minecraft()
    names: dict[str, InstalledGame] = {}
    for game in found:
        names.setdefault(game.name.lower(), game)  # the one from Steam comes first
    return [names[name] for name in sorted(names)]


def _installed(name: Any, folder: Any) -> list[InstalledGame]:
    title = canonical_game(str(name or ""))
    return [InstalledGame(title, folder=Path(str(folder)) if folder else None)] if title else []


def epic_games() -> list[InstalledGame]:
    """What the Epic Games Launcher has installed. On Linux, Heroic and Legendary take its place."""
    if sysinfo.IS_LINUX:
        settings = [Path.home() / ".config", Path.home() / ".var/app/com.heroicgameslauncher.hgl/config"]
        lists = [each / place / "installed.json" for each in settings for place in ("heroic/legendaryConfig/legendary", "legendary")]
    else:
        base = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Epic"
        if sysinfo.IS_MACOS:
            base = Path.home() / "Library" / "Application Support" / "Epic"
        lists = _entries(base / "EpicGamesLauncher" / "Data" / "Manifests")
    found: list[InstalledGame] = []
    for file in lists:
        try:
            data = json.loads(file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if file.suffix.lower() != ".item":
            games = [entry for entry in data.values() if isinstance(entry, dict) and not entry.get("is_dlc")]
            found += [game for entry in games for game in _installed(entry.get("title"), entry.get("install_path"))]
        elif (
            data.get("bIsApplication", True)
            and "engines" not in (data.get("AppCategories") or [])
            and data.get("MainGameAppName") in (None, "", data.get("AppName"))  # otherwise it is an add-on
        ):
            found += _installed(data.get("DisplayName"), data.get("InstallLocation"))
    return found


def _entries(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _games_in_the_registry() -> list[InstalledGame]:
    """Games that Windows can uninstall and that come from one of the other stores."""
    import winreg

    def read(key: Any, name: str) -> str:
        try:
            return str(winreg.QueryValueEx(key, name)[0])
        except OSError:
            return ""

    found: list[InstalledGame] = []
    for hive, view in (
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_CURRENT_USER, 0),
    ):
        try:
            folder = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
            with winreg.OpenKey(hive, folder, 0, winreg.KEY_READ | view) as programs:
                for name in [winreg.EnumKey(programs, number) for number in range(winreg.QueryInfoKey(programs)[0])]:
                    with winreg.OpenKey(programs, name) as program:
                        if _OTHER_STORE.search(f"{name}\n{read(program, 'UninstallString')}"):
                            found += _installed(read(program, "DisplayName"), read(program, "InstallLocation"))
        except OSError:
            continue
    return found


def _xbox_games() -> list[InstalledGame]:
    folders = [folder for drive in "CDEFGH" for folder in _entries(Path(f"{drive}:/XboxGames"))]
    games = [folder for folder in folders if folder.name != "GameSave" and not _NOT_GAME_FOLDERS.search(folder.name)]
    return [game for folder in games for game in _installed(folder.name, folder)]


def _mac_games() -> list[InstalledGame]:
    """Apps that call themselves a game, and the ones that Clipz knows. Battle.net keeps each game in a folder."""
    found: list[InstalledGame] = []
    for entry in (*_entries(Path("/Applications")), *_entries(Path.home() / "Applications")):
        for app in [entry] if entry.suffix == ".app" else [entry, *entry.glob("*.app")]:
            bundle = macos.app_bundle(str(app / "Contents")) if app.suffix == ".app" else None
            name = bundle.name if bundle else app.name
            if (bundle and _is_mac_game(bundle)) or profile_of(name) or game_of_program(name):
                found += _installed(name, app)
    return found


def _minecraft() -> list[InstalledGame]:
    """Minecraft comes from its own launcher or from one of many others, and no store lists it."""
    home = Path.home()
    places = [home / ".minecraft", home / ".local/share/PrismLauncher"]
    places += [home / ".var/app" / app for app in ("com.mojang.Minecraft", "org.prismlauncher.PrismLauncher")]
    if not sysinfo.IS_LINUX:
        roaming = Path(os.environ.get("APPDATA") or home / "Library" / "Application Support")
        places = [roaming / name for name in (".minecraft", "minecraft", "PrismLauncher")]
    return next((_installed("Minecraft", place) for place in places if place.is_dir()), [])
