"""CachyOS environment diagnostics and compositor hotkey guide."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .detector import detect_active_context
from .recorder import read_recorder_pid


def detect_compositor() -> str:
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "Hyprland"
    if os.environ.get("SWAYSOCK"):
        return "Sway"
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    if "kde" in desktop or "plasma" in desktop:
        return "KDE Plasma"
    if "gnome" in desktop:
        return "GNOME"
    if os.environ.get("WAYLAND_DISPLAY"):
        return "Wayland"
    if os.environ.get("DISPLAY"):
        return "X11"
    return "Headless / Unknown"


def run_doctor(cfg: dict[str, Any]) -> str:
    """Return a clean diagnostic report for CachyOS setup verification."""
    lines: list[str] = ["Clipz System Diagnostics (CachyOS / Arch Linux)", "=" * 52]

    os_release = Path("/etc/os-release")
    distro = "Unknown Linux"
    if os_release.is_file():
        for raw in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
            if raw.startswith("PRETTY_NAME="):
                distro = raw.split("=", 1)[1].strip().strip('"')
                break

    compositor = detect_compositor()
    session_type = os.environ.get("XDG_SESSION_TYPE", "unknown")
    lines.append(f"OS:           {distro}")
    lines.append(f"Session:      {session_type} ({compositor})")
    lines.append(f"Daemon PID:   {read_recorder_pid() or 'Not running'}")

    ctx = detect_active_context(cfg)
    lines.append(f"Active Focus: {ctx.game_name} (source={ctx.source}, is_game={ctx.is_game})")
    lines.append("")
    lines.append("Dependencies:")

    deps = [
        ("gpu-screen-recorder", True, "sudo pacman -S gpu-screen-recorder"),
        ("ffmpeg", True, "sudo pacman -S ffmpeg"),
        ("ffprobe", True, "sudo pacman -S ffmpeg"),
        ("notify-send", False, "sudo pacman -S libnotify"),
        ("pw-record", False, "sudo pacman -S pipewire"),
        ("hyprctl", False, "Hyprland active window detection"),
        ("kdotool", False, "KDE Plasma Wayland active window detection (AUR/extra)"),
        ("xdotool", False, "X11 active window detection"),
    ]
    missing_req: list[str] = []
    for binary, required, hint in deps:
        found = shutil.which(binary)
        status = "OK" if found else ("MISSING [REQUIRED]" if required else "optional")
        lines.append(f"  - {binary:<22} {status:<18} ({hint})")
        if required and not found:
            missing_req.append(binary)

    lines.append("")
    lines.append("Recommended Global Hotkey Bindings:")
    if compositor == "Hyprland":
        lines.extend(
            [
                "  Add to ~/.config/hypr/hyprland.conf:",
                "    bind = ALT, F10, exec, clipz save",
                "    bind = ALT, F9,  exec, clipz record-toggle",
                "    bind = ALT, F8,  exec, clipz bookmark",
                "    bind = ALT, F7,  exec, clipz screenshot",
            ]
        )
    elif compositor == "Sway":
        lines.extend(
            [
                "  Add to ~/.config/sway/config:",
                "    bindsym Mod1+F10 exec clipz save",
                "    bindsym Mod1+F9  exec clipz record-toggle",
                "    bindsym Mod1+F8  exec clipz bookmark",
            ]
        )
    else:
        if compositor == "KDE Plasma":
            lines.extend(
                [
                    "  Easiest: open the Clipz app → Settings → Shortcuts → enable system-wide hotkeys.",
                    "  Clipz assigns the keys in KDE for you (keep the app running in the tray).",
                    "  Or, without the app, add these in System Settings → Shortcuts → Add Command:",
                ]
            )
        else:
            lines.append("  Bind these commands in your desktop's keyboard shortcut settings:")
        lines.extend(
            [
                "    Save Clip (Alt+F10):      clipz save",
                "    Save Last 30s (Alt+F11):  clipz save --seconds 30",
                "    Toggle Rec (Alt+F9):      clipz record-toggle",
                "    Bookmark (Alt+F8):        clipz bookmark",
                "    Screenshot (Alt+F7):      clipz screenshot",
            ]
        )

    if missing_req:
        lines.append("")
        lines.append("Quick Fix on CachyOS:")
        lines.append("  sudo pacman -S --needed gpu-screen-recorder ffmpeg libnotify")

    return "\n".join(lines)
