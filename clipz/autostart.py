"""Starts Clipz when you log in, if you want: an XDG autostart entry, a macOS LaunchAgent or a Windows Run value."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from . import macos, sysinfo

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "Clipz"

_NEEDS_QUOTING = set(" \t\n\"'\\><~|&;$*?#()`")


def autostart_path() -> Path:
    if sysinfo.IS_MACOS:
        return Path.home() / "Library" / "LaunchAgents" / f"{macos.BUNDLE_ID}.plist"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "autostart" / "clipz.desktop"


def _exec_quote(arg: str) -> str:
    """Quote one argument for a desktop-entry Exec line."""
    if arg and not any(char in _NEEDS_QUOTING for char in arg):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return f'"{escaped}"'


def launch_command() -> list[str]:
    """Command that starts *this* installation of the app minimized to the tray."""
    if appimage := sysinfo.appimage_path():
        return [appimage, "--background"]
    if sysinfo.is_frozen():
        return [sys.executable, "--background"]
    root = Path(__file__).resolve().parent.parent
    source_launcher = root / "bin" / "clipz-app"
    if source_launcher.is_file():
        return [sys.executable, str(source_launcher), "--background"]
    installed = shutil.which("clipz-app")
    if installed:
        return [installed, "--background"]
    return [sys.executable, "-m", "clipz", "app", "--background"]


def launch_agent() -> dict[str, object]:
    """What macOS reads at login. The file alone is enough, and unloading the job would end the app that is running."""
    return {
        "Label": macos.BUNDLE_ID,
        "ProgramArguments": launch_command(),
        "RunAtLoad": True,
        "ProcessType": "Interactive",  # or macOS throttles it like a background job
        "LimitLoadToSessionType": "Aqua",
        "AbandonProcessGroup": True,  # the recorder may outlive the window
        "AssociatedBundleIdentifiers": [macos.BUNDLE_ID],  # so that System Settings lists it as Clipz
    }


def _windows_command() -> str:
    return subprocess.list2cmdline(launch_command())


def is_enabled() -> bool:
    if sysinfo.IS_WINDOWS:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                winreg.QueryValueEx(key, _RUN_VALUE)
            return True
        except OSError:
            return False
    return autostart_path().is_file()


def set_enabled(enabled: bool) -> None:
    if sysinfo.IS_WINDOWS:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, _windows_command())
            else:
                try:
                    winreg.DeleteValue(key, _RUN_VALUE)
                except OSError:
                    pass
        return
    path = autostart_path()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if sysinfo.IS_MACOS:
        path.write_bytes(plistlib.dumps(launch_agent()))
        return
    command = " ".join(_exec_quote(part) for part in launch_command())
    path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Clipz\n"
        "Comment=Start the Clipz replay buffer and auto-clipper in the tray\n"
        f"Exec={command}\n"
        "Icon=clipz\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n",
        encoding="utf-8",
    )
