"""Clip toolkit: probe, thumbnail, trim, Discord size-target compress, audio mix/mute, GIF, quota cleanup."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import sysinfo
from .config import cache_dir
from .db import ClipDatabase


@dataclass(frozen=True)
class MediaInfo:
    duration_sec: float
    size_bytes: int
    width: int
    height: int
    fps: float
    audio_tracks: int


def notify(title: str, body: str, *, enabled: bool = True) -> None:
    """Send a lightweight desktop notification via libnotify if available."""
    if not enabled:
        return
    if sysinfo.IS_WINDOWS:
        _notify_windows(title, body)
        return
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.run(
            ["notify-send", "-a", "Clipz", "-t", "3500", title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _notify_windows(title: str, body: str) -> None:
    """A tray balloon notification through PowerShell (no extra dependencies; text passed via the environment)."""
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; $n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.BalloonTipTitle = $env:CLIPZ_NOTIFY_TITLE; $n.BalloonTipText = $env:CLIPZ_NOTIFY_BODY; "
        "$n.Visible = $true; $n.ShowBalloonTip(4000); Start-Sleep -Seconds 5; $n.Dispose()"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
            env={**os.environ, "CLIPZ_NOTIFY_TITLE": title, "CLIPZ_NOTIFY_BODY": body},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **sysinfo.no_window_kwargs(),
        )
    except OSError:
        pass


def _parse_fps(rate_str: str) -> float:
    if not rate_str or rate_str == "0/0":
        return 0.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 2) if d > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(rate_str), 2)
    except ValueError:
        return 0.0


def probe_media(filepath: Path) -> MediaInfo:
    """Extract duration, dimensions, fps, and audio stream count via ffprobe."""
    size_bytes = filepath.stat().st_size if filepath.is_file() else 0
    if not shutil.which("ffprobe") or not filepath.is_file():
        return MediaInfo(0.0, size_bytes, 0, 0, 0.0, 0)

    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(filepath),
        ],
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return MediaInfo(0.0, size_bytes, 0, 0, 0.0, 0)

    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return MediaInfo(0.0, size_bytes, 0, 0, 0.0, 0)

    fmt = data.get("format", {})
    duration = 0.0
    try:
        duration = round(float(fmt.get("duration", 0.0)), 3)
    except (TypeError, ValueError):
        duration = 0.0

    width = 0
    height = 0
    fps = 0.0
    audio_tracks = 0
    for stream in data.get("streams", []):
        ctype = stream.get("codec_type")
        if ctype == "video" and width == 0:
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            fps = _parse_fps(str(stream.get("avg_frame_rate") or stream.get("r_frame_rate") or ""))
        elif ctype == "audio":
            audio_tracks += 1

    return MediaInfo(duration, size_bytes, width, height, fps, audio_tracks)


def generate_thumbnail(filepath: Path, output_path: Path | None = None, at_sec: float | None = None) -> Path | None:
    """Generate a lightweight JPEG thumbnail for the local clip library."""
    if not shutil.which("ffmpeg") or not filepath.is_file():
        return None
    thumbs_dir = cache_dir() / "thumbnails"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    target = output_path or (thumbs_dir / f"{filepath.stem}.jpg")

    seek = at_sec
    if seek is None:
        info = probe_media(filepath)
        seek = max(0.0, min(info.duration_sec * 0.25, 5.0)) if info.duration_sec > 0 else 0.0

    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{seek:.3f}",
        "-i",
        str(filepath),
        "-frames:v",
        "1",
        "-vf",
        "scale=480:-2",
        "-q:v",
        "5",
        str(target),
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20.0, check=False)
    if res.returncode == 0 and target.is_file() and target.stat().st_size > 0:
        return target
    return None


def _require_ffmpeg() -> None:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is not installed. Run: sudo pacman -S ffmpeg")


def trim_clip(
    input_path: Path,
    start_sec: float,
    end_sec: float,
    output_path: Path | None = None,
    *,
    accurate: bool = False,
) -> Path:
    """Trim a clip cleanly. Fast stream-copy by default, or frame-accurate re-encode."""
    _require_ffmpeg()
    if not input_path.is_file():
        raise FileNotFoundError(f"Clip not found: {input_path}")
    if start_sec < 0 or end_sec <= start_sec:
        raise ValueError(f"Invalid trim range: start={start_sec}, end={end_sec}")

    duration = end_sec - start_sec
    out = output_path or input_path.with_name(f"{input_path.stem}_trimmed{input_path.suffix}")

    if accurate:
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{start_sec:.3f}",
            "-i",
            str(input_path),
            "-t",
            f"{duration:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(out),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{start_sec:.3f}",
            "-i",
            str(input_path),
            "-t",
            f"{duration:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-c",
            "copy",
            "-avoid_negative_ts",
            "make_zero",
            "-movflags",
            "+faststart",
            str(out),
        ]

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180.0, check=False)
    if res.returncode != 0 or not out.is_file():
        raise RuntimeError(f"Trim failed: {res.stderr.strip()[-400:]}")
    return out


def compress_for_target_size(
    input_path: Path,
    target_mb: float = 10.0,
    output_path: Path | None = None,
    *,
    max_height: int = 720,
    audio_kbps: int = 96,
) -> Path:
    """Compress a clip to fit cleanly under a target size (e.g., Discord 10MB / 25MB / 50MB)."""
    _require_ffmpeg()
    if not input_path.is_file():
        raise FileNotFoundError(f"Clip not found: {input_path}")
    if target_mb <= 0.5:
        raise ValueError("target_mb must be greater than 0.5 MB")

    info = probe_media(input_path)
    duration = max(info.duration_sec, 1.0)
    # Leave 6% container/muxing overhead headroom so output stays strictly below target_mb
    usable_kbits = target_mb * 0.94 * 8192.0
    total_kbps = usable_kbits / duration
    chosen_audio_kbps = min(audio_kbps, max(48, int(total_kbps * 0.2))) if info.audio_tracks > 0 else 0
    video_kbps = max(250, int(math.floor(total_kbps - chosen_audio_kbps)))

    out = output_path or input_path.with_name(f"{input_path.stem}_{int(target_mb)}MB.mp4")

    vf_args: list[str] = []
    if max_height > 0 and info.height > max_height:
        vf_args = ["-vf", f"scale=-2:{max_height}"]

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-map",
        "0:v:0",
        *vf_args,
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-b:v",
        f"{video_kbps}k",
        "-maxrate",
        f"{int(video_kbps * 1.15)}k",
        "-bufsize",
        f"{int(video_kbps * 2)}k",
        "-pix_fmt",
        "yuv420p",
    ]
    if info.audio_tracks > 0:
        cmd.extend(["-map", "0:a:0", "-c:a", "aac", "-b:a", f"{chosen_audio_kbps}k"])
    else:
        cmd.append("-an")
    cmd.extend(["-movflags", "+faststart", str(out)])

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=300.0, check=False)
    if res.returncode != 0 or not out.is_file():
        raise RuntimeError(f"Compression failed: {res.stderr.strip()[-400:]}")
    return out


def process_audio_tracks(
    input_path: Path,
    mode: str,
    output_path: Path | None = None,
    *,
    keep_track: int = 0,
) -> Path:
    """Manipulate clip audio: 'mute-mic' (keep track 0), 'mix' (amix all tracks), 'mute-all', or 'extract-mp3'."""
    _require_ffmpeg()
    if not input_path.is_file():
        raise FileNotFoundError(f"Clip not found: {input_path}")

    info = probe_media(input_path)
    if mode == "extract-mp3":
        out = output_path or input_path.with_suffix(".mp3")
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out),
        ]
    elif mode == "mute-all":
        out = output_path or input_path.with_name(f"{input_path.stem}_muted{input_path.suffix}")
        cmd = ["ffmpeg", "-y", "-i", str(input_path), "-c:v", "copy", "-an", str(out)]
    elif mode == "mute-mic":
        out = output_path or input_path.with_name(f"{input_path.stem}_nomic{input_path.suffix}")
        if info.audio_tracks == 0:
            raise RuntimeError("Clip has no audio tracks.")
        idx = min(keep_track, info.audio_tracks - 1)
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            f"0:a:{idx}",
            "-c",
            "copy",
            str(out),
        ]
    elif mode == "mix":
        out = output_path or input_path.with_name(f"{input_path.stem}_mixed{input_path.suffix}")
        if info.audio_tracks < 2:
            shutil.copy2(input_path, out)
            return out
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-filter_complex",
            f"amix=inputs={info.audio_tracks}:duration=longest:normalize=0[aout]",
            "-map",
            "0:v:0",
            "-map",
            "[aout]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(out),
        ]
    else:
        raise ValueError(f"Unknown audio mode: {mode}")

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180.0, check=False)
    if res.returncode != 0 or not out.is_file():
        raise RuntimeError(f"Audio processing failed: {res.stderr.strip()[-400:]}")
    return out


def export_gif(
    input_path: Path,
    start_sec: float = 0.0,
    end_sec: float = 5.0,
    output_path: Path | None = None,
    *,
    fps: int = 15,
    width: int = 640,
) -> Path:
    """Export a crisp palette-optimized GIF from a clip segment."""
    _require_ffmpeg()
    if not input_path.is_file():
        raise FileNotFoundError(f"Clip not found: {input_path}")
    if start_sec < 0 or end_sec <= start_sec:
        raise ValueError("Invalid GIF start/end range")

    duration = end_sec - start_sec
    out = output_path or input_path.with_name(f"{input_path.stem}.gif")
    vf = f"fps={fps},scale={width}:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"

    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{start_sec:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(input_path),
        "-vf",
        vf,
        "-loop",
        "0",
        str(out),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180.0, check=False)
    if res.returncode != 0 or not out.is_file():
        raise RuntimeError(f"GIF export failed: {res.stderr.strip()[-400:]}")
    return out


def extract_frame(input_path: Path, at_sec: float, output_path: Path | None = None) -> Path:
    """Save the frame at `at_sec` as a full-resolution PNG next to the clip."""
    _require_ffmpeg()
    if not input_path.is_file():
        raise FileNotFoundError(f"Clip not found: {input_path}")
    out = output_path or input_path.with_name(f"{input_path.stem}_frame_{int(max(0.0, at_sec) * 1000)}ms.png")
    cmd = ["ffmpeg", "-y", "-ss", f"{max(0.0, at_sec):.3f}", "-i", str(input_path), "-frames:v", "1", str(out)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60.0, check=False)
    if res.returncode != 0 or not out.is_file():
        raise RuntimeError(f"Frame export failed: {res.stderr.strip()[-400:]}")
    return out


def remove_segment(
    input_path: Path,
    start_sec: float,
    end_sec: float,
    output_path: Path | None = None,
) -> Path:
    """Cut [start, end] out of a clip and join what remains (frame-accurate re-encode)."""
    _require_ffmpeg()
    if not input_path.is_file():
        raise FileNotFoundError(f"Clip not found: {input_path}")
    total = probe_media(input_path).duration_sec
    if start_sec < 0 or end_sec <= start_sec:
        raise ValueError(f"Invalid range: start={start_sec}, end={end_sec}")
    keep_head = start_sec > 0.05
    keep_tail = end_sec < total - 0.05
    if not keep_head and not keep_tail:
        raise ValueError("That would remove the whole clip.")
    out = output_path or input_path.with_name(f"{input_path.stem}_cut{input_path.suffix}")

    with tempfile.TemporaryDirectory(prefix="clipz_cut_", dir=str(out.parent)) as work:
        parts: list[Path] = []
        if keep_head:
            parts.append(trim_clip(input_path, 0.0, start_sec, Path(work) / f"a{input_path.suffix}", accurate=True))
        if keep_tail:
            parts.append(trim_clip(input_path, end_sec, total, Path(work) / f"b{input_path.suffix}", accurate=True))
        if len(parts) == 1:
            shutil.move(str(parts[0]), str(out))
            return out
        listing = Path(work) / "parts.txt"
        listing.write_text("".join(f"file '{p}'\n" for p in parts), encoding="utf-8")
        cmd = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
            "-map", "0", "-c", "copy", "-movflags", "+faststart", str(out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300.0, check=False)
        if res.returncode != 0 or not out.is_file():
            raise RuntimeError(f"Cut failed: {res.stderr.strip()[-400:]}")
    return out


def generate_timeline_strip(
    input_path: Path,
    frames: int = 12,
    height: int = 64,
    cancel: threading.Event | None = None,
) -> Path | None:
    """A single JPEG of evenly spaced frames, drawn behind the editor timeline. Cached per clip version."""
    if not shutil.which("ffmpeg") or not input_path.is_file():
        return None
    stat = input_path.stat()
    directory = cache_dir() / "timeline"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{input_path.stem}_{int(stat.st_mtime)}_{stat.st_size}.jpg"
    if target.is_file() and target.stat().st_size > 0:
        return target
    duration = probe_media(input_path).duration_sec
    if duration <= 0:
        return None
    cmd = [
        "ffmpeg", "-y", "-skip_frame", "nokey", "-i", str(input_path), "-an", "-vf",
        f"fps={frames}/{duration:.3f},scale=-2:{height},tile={frames}x1",
        "-frames:v", "1", "-q:v", "6", str(target),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 90.0
    while True:
        try:
            proc.wait(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if (cancel is not None and cancel.is_set()) or time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                target.unlink(missing_ok=True)
                return None
    if proc.returncode == 0 and target.is_file() and target.stat().st_size > 0:
        return target
    target.unlink(missing_ok=True)
    return None


def enforce_storage_quota(db: ClipDatabase, max_storage_gb: float, *, dry_run: bool = False) -> list[dict[str, Any]]:
    """Prune oldest non-favorited clips until total clip storage is under max_storage_gb."""
    if max_storage_gb <= 0:
        return []
    limit_bytes = int(max_storage_gb * (1024**3))
    total = db.total_storage_bytes()
    if total <= limit_bytes:
        return []

    removed: list[dict[str, Any]] = []
    for clip in db.oldest_non_favorites():
        if total <= limit_bytes:
            break
        clip_path = Path(clip["filepath"])
        thumb_path = Path(clip["thumbnail_path"]) if clip.get("thumbnail_path") else None
        if not dry_run:
            if clip_path.is_file():
                try:
                    clip_path.unlink()
                except OSError:
                    continue
            elif clip_path.exists():
                continue
            if thumb_path and thumb_path.is_file():
                try:
                    thumb_path.unlink()
                except OSError:
                    pass
            db.delete_clip(int(clip["id"]))
        total -= int(clip.get("size_bytes") or 0)
        removed.append(clip)
    return removed
