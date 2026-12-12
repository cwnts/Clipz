"""Environment diagnostics (Linux and Windows) and hotkey guide."""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path
from typing import Any

from . import sysinfo
from .detector import detect_active_context
from .recorder import read_recorder_pid


def detect_compositor() -> str:
    if sysinfo.IS_WINDOWS:
        return "Windows"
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


def _os_name() -> str:
    if sysinfo.IS_WINDOWS:
        return f"Windows {platform.release()} ({platform.version()})"
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        for raw in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
            if raw.startswith("PRETTY_NAME="):
                return raw.split("=", 1)[1].strip().strip('"')
    return "Unknown Linux"


def run_doctor(cfg: dict[str, Any]) -> str:
    """Return a clean diagnostic report for setup verification."""
    from . import integrations
    from .recorder import recorder_unavailable_reason

    lines: list[str] = ["Clipz System Diagnostics", "=" * 52]
    compositor = detect_compositor()
    lines.append(f"OS:           {_os_name()}")
    if not sysinfo.IS_WINDOWS:
        lines.append(f"Session:      {os.environ.get('XDG_SESSION_TYPE', 'unknown')} ({compositor})")
    lines.append(f"Recorder PID: {read_recorder_pid() or 'none (ffmpeg backend or not running)'}")

    ctx = detect_active_context(cfg)
    lines.append(f"Active Focus: {ctx.game_name} (source={ctx.source}, is_game={ctx.is_game})")

    lines.append("")
    lines.append("Recorder:")
    if sysinfo.IS_LINUX and shutil.which("gpu-screen-recorder"):
        lines.append("  gpu-screen-recorder (GPU capture, replay buffer in RAM)")
    elif shutil.which("ffmpeg"):
        from .ffbuffer import capture_methods, choose_video_encoder, list_dshow_audio_devices, pick_system_audio_device

        lines.append(f"  ffmpeg segment buffer  ·  capture: {', '.join(capture_methods(cfg))}  ·  encoder: {choose_video_encoder()}")
        if sysinfo.IS_WINDOWS:
            devices = list_dshow_audio_devices()
            loopback = pick_system_audio_device(devices)
            lines.append(f"  Audio devices found: {', '.join(devices) if devices else 'none'}")
            lines.append(
                f"  System-audio capture: {loopback or 'NOT AVAILABLE (enable Stereo Mix or install virtual-audio-capturer, then pick it in Settings → Capture)'}"
            )
    else:
        lines.append(f"  NO RECORDER: {recorder_unavailable_reason(cfg)}")

    lines.append("")
    lines.append("Supported games:")
    for status in integrations.detect(cfg):
        where = f"  {status.install_path}" if status.install_path else ""
        lines.append(f"  - {status.name:<20} {integrations.STATE_LABELS[status.state]:<14}{where}")
    lines.append("")
    lines.append("Dependencies:")

    if sysinfo.IS_WINDOWS:
        deps = [
            ("ffmpeg", True, "bundled with Clipz, or: winget install Gyan.FFmpeg"),
            ("ffprobe", True, "bundled with Clipz, or: winget install Gyan.FFmpeg"),
        ]
    else:
        deps = [
            ("gpu-screen-recorder", False, "sudo pacman -S gpu-screen-recorder (recommended on Linux)"),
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
    if sysinfo.IS_WINDOWS:
        lines.extend(
            [
                "  Open Clipz → Settings → Shortcuts → enable system-wide hotkeys.",
                "  Clipz registers the keys with Windows (keep it running in the tray).",
                "  Keys already used by another program are reported as conflicts.",
            ]
        )
    elif compositor == "Hyprland":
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
        lines.append("Quick Fix:")
        lines.append(
            "  winget install Gyan.FFmpeg" if sysinfo.IS_WINDOWS else "  sudo pacman -S --needed gpu-screen-recorder ffmpeg libnotify"
        )

    return "\n".join(lines)
