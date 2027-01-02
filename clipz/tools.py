"""Clip toolkit: probe, thumbnail, trim, Discord size-target compress, audio mix/mute, GIF, quota cleanup."""

from __future__ import annotations

import json
import math
import os
import shutil
import statistics
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import macos, sysinfo
from .config import cache_dir
from .db import ClipDatabase
from .film import finish


_SAMPLE_SIZE = (48, 27)


@dataclass(frozen=True)
class MediaInfo:
    duration_sec: float
    size_bytes: int
    width: int
    height: int
    fps: float
    audio_tracks: int


def _run(cmd: list[str], *, timeout: float, check: bool = False) -> subprocess.CompletedProcess[str]:
    """Run ffmpeg/ffprobe quietly: output captured, never waiting for input, no console window on Windows."""
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=check,
        **sysinfo.no_window_kwargs(),
    )


def notify(title: str, body: str, *, enabled: bool = True) -> None:
    """Show a short desktop notification, if this system has a way to do that."""
    if not enabled:
        return
    if sysinfo.IS_MACOS:
        macos.notify(title, body)
        return
    if sysinfo.IS_WINDOWS:
        _notify_windows(title, body)
        return
    from .dbus_wire import notify_dbus

    if notify_dbus(title, body):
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
    except (OSError, ValueError, subprocess.SubprocessError):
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

    res = _run(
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
    res = _run(cmd, timeout=20.0, check=False)
    if res.returncode == 0 and target.is_file() and target.stat().st_size > 0:
        return target
    return None


def _sample_frames(
    filepath: Path, duration: float, count: int = 14, cancel: threading.Event | None = None
) -> list[tuple[float, bytes]]:
    """Tiny RGB stills spread over the clip. Only keyframes are decoded, so even a long clip takes a moment."""
    width, height = _SAMPLE_SIZE
    cmd = [
        "ffmpeg", "-v", "error", "-threads", "1", "-skip_frame", "nokey", "-i", str(filepath), "-map", "0:v:0", "-vf",
        f"fps={count}/{duration:.3f},scale={width}:{height}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]  # fmt: skip
    cmd, extra = sysinfo.background_command(cmd)
    try:
        with tempfile.TemporaryFile() as pictures:
            finish(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=pictures, stderr=subprocess.DEVNULL, **extra), cancel, 45.0)
            if cancel is not None and cancel.is_set():
                return []
            pictures.seek(0)
            data = pictures.read()
    except OSError:
        return []
    size = width * height * 3
    step = duration / count
    return [(i * step, data[i * size : (i + 1) * size]) for i in range(len(data) // size)]


_ACTION_HZ = 4  # quarter-second bins for both the microphone/game mix and the picture


def _audio_surges(filepath: Path, tracks: int, cancel: threading.Event | None = None) -> list[float]:
    """Rises in RMS over the preceding two seconds. Keep decoded PCM out of the Python heap."""
    mix = ["-map", "0:a:0"]
    if tracks > 1:
        inputs = "".join(f"[0:a:{i}]" for i in range(tracks))
        mix = ["-filter_complex", f"{inputs}amix=inputs={tracks}:duration=longest"]
    cmd, extra = sysinfo.background_command([
        "ffmpeg", "-v", "error", "-i", str(filepath), *mix, "-ac", "1", "-ar", "8000", "-f", "s16le", "-",
    ])
    surges: list[float] = []
    levels: list[float] = []
    try:
        with tempfile.TemporaryFile() as pcm:
            if not finish(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=pcm, stderr=subprocess.DEVNULL, **extra), cancel, 60.0):
                return []
            pcm.seek(0)
            while chunk := pcm.read(2 * 8000 // _ACTION_HZ):
                samples = struct.unpack(f"<{len(chunk) // 2}h", chunk)
                rms = math.sqrt(sum(s * s for s in samples) / len(samples))
                level = 20 * math.log10(max(32, rms))
                floor = statistics.median(levels[-2 * _ACTION_HZ:]) if levels else level
                surges.append(max(0.0, level - floor - 3.0))
                levels.append(level)
    except OSError:
        return []
    return surges


def detect_action_moments(
    filepath: Path, max_moments: int = 3, *, cancel: threading.Event | None = None
) -> list[tuple[float, str]]:
    """Find separated peaks of action, even with only sound or only a picture."""
    if max_moments <= 0:
        return []
    try:
        media = probe_media(filepath)
    except (OSError, subprocess.SubprocessError):
        return []
    duration = media.duration_sec
    if not math.isfinite(duration) or duration <= 0:
        return []
    audio = _audio_surges(filepath, media.audio_tracks, cancel) if media.audio_tracks else []
    motion: dict[int, float] = {}
    previous = b""
    contrast = 0.0
    if media.width and not (cancel is not None and cancel.is_set()):
        for at, frame in _sample_frames(filepath, duration, min(600, math.ceil(duration * _ACTION_HZ)), cancel):
            if not frame:
                continue
            spread = statistics.pstdev(frame)
            if previous:
                delta = sum(abs(a - b) for a, b in zip(frame, previous)) / len(frame)
                activity = delta + abs(spread - contrast) * 0.5
                if activity > 1.0:
                    motion[round(at * _ACTION_HZ)] = activity
            previous, contrast = frame, spread

    # Keyframes are sparse. Reward audio peaks within half a second of a visual change.
    loudest = max(audio, default=0) or 1
    busiest = max(motion.values(), default=0) or 1
    scores = {i: 0.45 * value / busiest for i, value in motion.items()}
    for i, value in enumerate(audio):
        if value > 0:
            nearby = max(motion.get(j, 0) for j in range(i - 2, i + 3))
            scores[i] = 0.55 * value / loudest + 0.45 * nearby / busiest
    peaks: list[tuple[float, str]] = []
    for index in sorted(scores, key=scores.get, reverse=True):
        at = round(index / _ACTION_HZ, 2)
        if scores[index] < 0.15:
            break
        if at < duration and all(abs(at - chosen) >= 4.0 for chosen, _ in peaks):
            peaks.append((at, "ActionPeak"))
            if len(peaks) == max_moments:
                break
    return sorted(peaks)


def _still_score(frame: bytes) -> float:
    """Prefer bright, colourful, detailed frames over black scopes, loading screens and flashes."""
    lumas: list[float] = []
    warm: list[int] = []
    cool: list[float] = []
    for i in range(0, len(frame), 3):
        r, g, b = frame[i], frame[i + 1], frame[i + 2]
        lumas.append(0.299 * r + 0.587 * g + 0.114 * b)
        warm.append(r - g)
        cool.append((r + g) / 2 - b)
    count = len(lumas) or 1

    def spread(values: list[Any]) -> tuple[float, float]:
        mean = sum(values) / count
        return mean, math.sqrt(sum((v - mean) ** 2 for v in values) / count)

    mean_luma, contrast = spread(lumas)
    warm_mean, warm_dev = spread(warm)
    cool_mean, cool_dev = spread(cool)
    colour = math.hypot(warm_dev, cool_dev) + 0.3 * math.hypot(warm_mean, cool_mean)
    dark = sum(1 for v in lumas if v < 18) / count
    blown = sum(1 for v in lumas if v > 238) / count
    return colour + 0.55 * contrast + 0.12 * min(mean_luma, 120.0) - 170 * max(0.0, dark - 0.12) - 130 * max(0.0, blown - 0.2)


def pick_still_time(
    filepath: Path, duration: float, key_moment: float, cancel: threading.Event | None = None
) -> float:
    """The moment that makes the best picture of a clip: a good-looking frame, ideally close to the action."""
    if duration <= 0:
        return 0.0
    best, best_score = min(max(0.0, key_moment), max(0.0, duration - 0.2)), float("-inf")
    for at, frame in _sample_frames(filepath, duration, cancel=cancel):
        if at < min(1.0, duration * 0.05):
            continue
        closeness = 1.0 - min(1.0, abs(at - key_moment) / max(6.0, duration * 0.5))
        score = _still_score(frame) + 16.0 * closeness
        if score > best_score:
            best, best_score = at, score
    return min(best, max(0.0, duration - 0.2))


def extract_still(filepath: Path, at_sec: float, output_path: Path, *, width: int = 640, quality: int = 4) -> Path | None:
    """Save one frame as a JPEG no wider than `width`. Returns None instead of raising: pictures are optional."""
    if not shutil.which("ffmpeg") or not filepath.is_file():
        return None
    output_path.parent.mkdir(parents=True, exist_ok=True)
    partial = output_path.with_name(f".{output_path.stem}.{os.getpid()}.{threading.get_ident()}.jpg")
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, at_sec):.3f}", "-i", str(filepath), "-frames:v", "1", "-vf",
        f"scale='min({width},iw)':-2:flags=lanczos", "-q:v", str(quality), str(partial),
    ]  # fmt: skip
    cmd, extra = sysinfo.background_command(cmd)
    try:
        res = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30.0, check=False, **extra
        )
        if res.returncode == 0 and partial.is_file() and partial.stat().st_size > 0:
            partial.replace(output_path)
            return output_path
    except (OSError, subprocess.SubprocessError):
        pass
    partial.unlink(missing_ok=True)
    return None


def _require_ffmpeg() -> None:
    if not shutil.which("ffmpeg"):
        raise RuntimeError(f"ffmpeg was not found. {sysinfo.ffmpeg_install_hint()}")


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

    res = _run(cmd, timeout=180.0, check=False)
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

    res = _run(cmd, timeout=300.0, check=False)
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

    res = _run(cmd, timeout=180.0, check=False)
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
    res = _run(cmd, timeout=180.0, check=False)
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
    res = _run(cmd, timeout=60.0, check=False)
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
        res = _run(cmd, timeout=300.0, check=False)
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
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **sysinfo.no_window_kwargs()
    )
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


def remove_file(path: Path, patience: float = 3.0) -> None:
    """Delete a file. Windows refuses while a helper is still reading it, so give that one a moment to finish."""
    until = time.monotonic() + patience
    while True:
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= until:
                raise
            time.sleep(0.05)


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
