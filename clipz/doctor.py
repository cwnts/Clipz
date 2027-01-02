"""Checks this computer and explains what is missing, on Linux, macOS and Windows."""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path
from typing import Any

from . import linux_capture, macos, sysinfo
from .detector import detect_active_context
from .recorder import read_recorder_pid


def detect_compositor() -> str:
    if sysinfo.IS_WINDOWS:
        return "Windows"
    if sysinfo.IS_MACOS:
        return "macOS"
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
    return "Unknown"


def _os_name() -> str:
    if sysinfo.IS_WINDOWS:
        return f"Windows {platform.release()} ({platform.version()})"
    if sysinfo.IS_MACOS:
        return f"macOS {platform.mac_ver()[0]} ({'Apple silicon' if platform.machine() == 'arm64' else 'Intel'})"
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        for raw in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
            if raw.startswith("PRETTY_NAME="):
                return raw.split("=", 1)[1].strip().strip('"')
    return "Unknown Linux"


def _recorder_lines(cfg: dict[str, Any]) -> list[str]:
    from .recorder import recorder_unavailable_reason, uses_gsr

    problem = recorder_unavailable_reason(cfg)
    if problem:
        return [f"  NOT AVAILABLE: {problem}"]
    if uses_gsr(cfg):
        return ["  gpu-screen-recorder, with the replay buffer in memory"]
    from .ffbuffer import capture_methods, choose_video_encoder

    methods = capture_methods(cfg)
    if methods[0] in linux_capture.METHODS:
        how = "encoding on the graphics card" if linux_capture.encodes() else "with ffmpeg encoding"
        asks = ". The desktop asks once which screen to share" if methods[0] == linux_capture.PORTAL else ""
        return [f"  Clipz's own recorder, {how}{asks}"]
    lines = [f"  ffmpeg, capturing with {' or '.join(methods)}"]
    if methods[0] != "screencapturekit":
        lines.append(f"  Video encoder: {choose_video_encoder()}")
    return lines


def _windows_sound_lines() -> list[str]:
    from . import win_audio
    from .ffbuffer import list_dshow_audio_devices, pick_system_audio_device

    wasapi = win_audio.status()
    if wasapi.get("loopback"):
        speaker = wasapi.get("speaker") or "default Windows output"
        mic = wasapi.get("microphone") or "none"
        return [
            f"  System audio: recorded directly via built-in WASAPI ({speaker})",
            f"  Microphone: {mic}",
        ]
    devices = list_dshow_audio_devices()
    loopback = pick_system_audio_device(devices)
    missing = "NOT AVAILABLE. Enable Stereo Mix or use the packaged Clipz app with built-in WASAPI audio"
    return [
        f"  Audio devices: {', '.join(devices) if devices else 'none'}",
        f"  System audio: {loopback or missing}",
    ]


def _mac_lines(cfg: dict[str, Any]) -> list[str]:
    from .ffbuffer import capture_methods, list_avfoundation_audio_devices, pick_system_audio_device

    allowed = macos.screen_allowed()
    lines = [f"  Screen recording: {'allowed' if allowed else 'NOT ALLOWED. ' + macos.permission_help('screen')}"]
    microphone = macos.microphone_state()
    if microphone == "allowed":
        lines.append("  Microphone: allowed")
    elif microphone == "undecided":
        lines.append("  Microphone: macOS asks when Clipz first uses it")
    else:
        lines.append(f"  Microphone: NOT ALLOWED. {macos.permission_help('microphone')}")
    lines.append("")
    lines.append("Displays and sound:")
    for display in macos.displays():
        main = ", the main one" if display["main"] else ""
        lines.append(f"  Display {display['number']}: {display['width']} x {display['height']}{main}")
    if capture_methods(cfg)[0] == "screencapturekit":
        lines.append("  System audio: recorded directly")
        names = macos.microphones()
    else:
        names = list_avfoundation_audio_devices()
        loopback = pick_system_audio_device(names)
        advice = "NOT AVAILABLE. Use the Clipz app, which records it directly, or install a loopback device such as BlackHole"
        lines.append(f"  System audio: {'through ' + loopback if loopback else advice}")
    lines.append(f"  Microphones: {', '.join(names) if names else 'none'}")
    return lines


def _dependencies() -> list[tuple[str, bool, str]]:
    """(program, whether Clipz needs it, how to get it or what it is for)."""
    if not sysinfo.IS_LINUX:
        hint = sysinfo.ffmpeg_install_hint()
        extra = (
            [(macos.HELPER, False, "part of the Clipz app: captures the screen together with its sound")]
            if sysinfo.IS_MACOS
            else [("clipz-win-audio.exe", False, "part of the Clipz app: captures Windows system audio directly")]
        )
        return [("ffmpeg", True, hint), ("ffprobe", True, hint), *extra]
    return [
        (linux_capture.HELPER, False, "part of Clipz: records the screen on Wayland"),
        ("gpu-screen-recorder", False, "optional: records X11 desktops, and AMD and Intel graphics, with less work"),
        ("ffmpeg", True, "bundled in AppImage and self-contained installs"),
        ("ffprobe", True, "bundled in AppImage and self-contained installs"),
        ("notify-send", False, "optional (built-in DBus notifications active)"),
        ("pw-record", False, "optional (built-in ffmpeg audio listener active)"),
        ("hyprctl", False, "finds the active window on Hyprland"),
        ("kdotool", False, "finds the active window on KDE Plasma"),
        ("xdotool", False, "optional on X11 (built-in X11 window lookup active)"),
    ]


def _hotkey_lines(cfg: dict[str, Any], compositor: str) -> list[str]:
    in_app = "  Open Clipz, go to Settings, then Hotkeys, and switch on hotkeys that work in games."
    if sysinfo.IS_WINDOWS:
        return [
            in_app,
            "  Clipz registers the keys with Windows, so keep it running in the tray.",
            "  Keys that another program already uses are reported there.",
        ]
    if sysinfo.IS_MACOS:
        return [
            in_app,
            "  Clipz registers the keys with macOS, so keep it running in the menu bar. No permission is needed.",
            "  Keys that macOS or another app already uses are reported there.",
        ]
    keys = {action: str(key) for action, key in cfg.get("shortcuts", {}).items()}
    commands = [
        ("save_clip", "Save clip", "clipz save"),
        ("save_30s", "Save the last 30 seconds", "clipz save --seconds 30"),
        ("toggle_recording", "Start or stop recording", "clipz record-toggle"),
        ("bookmark", "Add a bookmark", "clipz bookmark"),
        ("screenshot", "Take a screenshot", "clipz screenshot"),
    ]
    if compositor == "Hyprland":
        lines = ["  Add to ~/.config/hypr/hyprland.conf:"]
        return lines + [f"    bind = {_hyprland_key(keys.get(action, ''))}, exec, {command}" for action, _, command in commands]
    if compositor == "Sway":
        lines = ["  Add to ~/.config/sway/config:"]
        return lines + [f"    bindsym {_sway_key(keys.get(action, ''))} exec {command}" for action, _, command in commands]
    lines = [in_app, "  Or bind these commands yourself in the keyboard settings of your desktop:"]
    return lines + [f"    {label + ' (' + keys.get(action, '') + '):':<44} {command}" for action, label, command in commands]


def _split_key(sequence: str) -> tuple[list[str], str]:
    *modifiers, key = [part for part in sequence.split("+") if part] or [""]
    return modifiers, key


def _hyprland_key(sequence: str) -> str:
    modifiers, key = _split_key(sequence)
    names = {"Ctrl": "CTRL", "Alt": "ALT", "Shift": "SHIFT", "Meta": "SUPER"}
    return f"{' '.join(names.get(name, name.upper()) for name in modifiers)}, {key}"


def _sway_key(sequence: str) -> str:
    modifiers, key = _split_key(sequence)
    names = {"Ctrl": "Ctrl", "Alt": "Mod1", "Shift": "Shift", "Meta": "Mod4"}
    return "+".join([*(names.get(name, name) for name in modifiers), key])


def run_doctor(cfg: dict[str, Any]) -> str:
    """A plain report of what Clipz found on this computer."""
    from . import integrations

    compositor = detect_compositor()
    lines = ["Clipz report", "=" * 52, f"System:       {_os_name()}"]
    if sysinfo.IS_LINUX:
        lines.append(f"Session:      {os.environ.get('XDG_SESSION_TYPE', 'unknown')} ({compositor})")
        lines.append(f"Recorder PID: {read_recorder_pid() or 'not running'}")
    context = detect_active_context(cfg)
    lines.append(f"Playing now:  {context.game_name if context.is_game else 'no game'}")
    gpu = sysinfo.gpu_summary()
    if gpu:
        gpu_name = gpu.get("name") or "Graphics card"
        parts = [f"{gpu.get('gpu_percent', 0)}% load"]
        if "encoder_percent" in gpu:
            parts.append(f"{gpu['encoder_percent']}% encoder")
        if gpu.get("vram_total_mb"):
            parts.append(f"{gpu.get('vram_used_mb', 0)}/{gpu['vram_total_mb']} MiB VRAM")
        lines.append(f"Graphics:     {gpu_name} ({', '.join(parts)})")

    lines += ["", "Recorder:", *_recorder_lines(cfg)]
    if sysinfo.IS_WINDOWS and shutil.which("ffmpeg"):
        lines += _windows_sound_lines()
    if sysinfo.IS_MACOS:
        lines += _mac_lines(cfg)

    lines += ["", "Supported games:"]
    for status in integrations.detect(cfg):
        where = f"  {status.install_path}" if status.install_path else ""
        lines.append(f"  - {status.name:<20} {integrations.STATE_LABELS[status.state]:<14}{where}")

    lines += ["", "Programs:"]
    missing: list[str] = []
    for binary, required, hint in _dependencies():
        found = linux_capture.helper_path() if binary == linux_capture.HELPER else shutil.which(binary)
        state = "found" if found else ("MISSING" if required else "optional")
        lines.append(f"  - {binary:<22} {state:<10} {found or hint}")
        if required and not found:
            missing.append(binary)

    lines += ["", "Hotkeys:", *_hotkey_lines(cfg, compositor)]
    if missing:
        packages = "sudo pacman -S --needed ffmpeg libnotify"
        lines += ["", "To fix this:", f"  {packages if sysinfo.IS_LINUX else sysinfo.ffmpeg_install_hint()}"]
    return "\n".join(lines)
