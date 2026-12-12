"""Optional 'launch Clipz when I log in' support via an XDG autostart entry."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

_NEEDS_QUOTING = set(" \t\n\"'\\><~|&;$*?#()`")


def autostart_path() -> Path:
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
    root = Path(__file__).resolve().parent.parent
    source_launcher = root / "bin" / "clipz-app"
    if source_launcher.is_file():
        return [sys.executable, str(source_launcher), "--background"]
    installed = shutil.which("clipz-app")
    if installed:
        return [installed, "--background"]
    return [sys.executable, "-m", "clipz", "app", "--background"]


def is_enabled() -> bool:
    return autostart_path().is_file()


def set_enabled(enabled: bool) -> None:
    path = autostart_path()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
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
