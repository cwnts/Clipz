"""Windows Core Audio (WASAPI) loopback & microphone helper wrapper (zero Stereo Mix or virtual driver needed)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import sysinfo
from .config import cache_dir

HELPER = "clipz-win-audio.exe"


def _bundled_candidates() -> list[Path]:
    root = sysinfo.install_dir()
    return [
        root / "ffmpeg" / HELPER,
        root / "bin" / HELPER,
        root / HELPER,
        cache_dir() / "bin" / HELPER,
    ]


def helper_path(*, compile_if_missing: bool = True) -> str | None:
    """Path to clipz-win-audio.exe on Windows, compiling from source once into cache if running unfrozen."""
    if not sysinfo.IS_WINDOWS:
        return None
    for candidate in _bundled_candidates():
        if candidate.is_file():
            return str(candidate)
    on_path = shutil.which(HELPER) or shutil.which("clipz-win-audio")
    if on_path:
        return on_path
    if compile_if_missing and not sysinfo.is_frozen():
        source = Path(__file__).resolve().parent.parent / "packaging" / "windows" / "clipz_win_audio.cs"
        builder = source.parent / "build_audio_helper.py"
        if source.is_file() and builder.is_file():
            try:
                import importlib.util

                spec = importlib.util.spec_from_file_location("build_audio_helper", builder)
                if spec and spec.loader:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    built = mod.build(cache_dir() / "bin" / HELPER, source)
                    return str(built)
            except Exception:  # noqa: BLE001
                return None
    return None


def status() -> dict[str, Any]:
    """Query default Windows speaker loopback and microphone status via WASAPI."""
    exe = helper_path()
    if not exe:
        return {"loopback": False, "speaker": "", "microphone": ""}
    try:
        res = subprocess.run(
            [exe, "status"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            check=False,
            **sysinfo.no_window_kwargs(),
        )
        data = json.loads(res.stdout.strip() or "{}")
        return data if isinstance(data, dict) else {"loopback": False, "speaker": "", "microphone": ""}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"loopback": False, "speaker": "", "microphone": ""}


def build_loopback_command(rate: int = 48000) -> list[str]:
    """Command streaming 16-bit stereo WASAPI speaker loopback PCM to stdout."""
    exe = helper_path() or HELPER
    return [exe, "loopback", "--rate", str(rate)]


def build_mic_command(rate: int = 16000, channels: int = 1) -> list[str]:
    """Command streaming 16-bit WASAPI default microphone PCM to stdout."""
    exe = helper_path() or HELPER
    return [exe, "mic", "--rate", str(rate), "--channels", str(channels)]


def loopback_input_args(rate: int = 48000) -> list[str]:
    """FFmpeg input arguments consuming build_loopback_command's stdout over pipe:0."""
    return ["-thread_queue_size", "1024", "-f", "s16le", "-ar", str(rate), "-ac", "2", "-i", "pipe:0"]
