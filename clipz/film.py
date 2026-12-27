"""What the editor's timeline shows of a clip: a strip of small pictures and the shape of its sound."""

from __future__ import annotations

import array
import hashlib
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import sysinfo
from .config import cache_dir

STRIP_FRAMES = 40
STRIP_HEIGHT = 60
_PEAKS_PER_SECOND = 50
_MOST_PEAKS = 6000


def _finish(process: subprocess.Popen[bytes], cancel: threading.Event | None, limit: float = 90.0) -> bool:
    """Wait for ffmpeg, but not longer than somebody is interested in the result."""
    deadline = time.monotonic() + limit
    while True:
        try:
            return process.wait(timeout=0.1) == 0
        except subprocess.TimeoutExpired:
            if (cancel is not None and cancel.is_set()) or time.monotonic() > deadline:
                process.kill()
                process.wait()
                return False


def picture_strip(path: Path, duration: float, cancel: threading.Event | None = None) -> Path | None:
    """One image with STRIP_FRAMES pictures of the clip side by side, evenly spread over it. Kept for the next time."""
    if duration <= 0 or shutil.which("ffmpeg") is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    folder = cache_dir() / "film"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(f"{path}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8", "replace")).hexdigest()[:24]
    target = folder / f"{name}.jpg"
    if target.is_file() and target.stat().st_size > 0:
        return target
    half_done = folder / f"{name}.{threading.get_ident()}.jpg"
    # Reading only the key frames is many times faster, and a long clip has enough of them.
    keys_only = ["-skip_frame", "nokey"] if duration > STRIP_FRAMES else []
    command = [
        "ffmpeg", "-v", "error", "-nostdin", "-y", *keys_only, "-i", str(path), "-an", "-sn", "-vf",
        f"fps={STRIP_FRAMES}/{duration:.3f}:start_time=0,scale=-2:{STRIP_HEIGHT},"
        f"tpad=stop=-1:stop_mode=clone,tile={STRIP_FRAMES}x1",
        "-frames:v", "1", "-q:v", "5", str(half_done),
    ]  # fmt: skip
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **sysinfo.no_window_kwargs(),
    )  # fmt: skip
    if _finish(process, cancel) and half_done.is_file() and half_done.stat().st_size > 0:
        half_done.replace(target)
        return target
    half_done.unlink(missing_ok=True)
    return None


def sound_shape(path: Path, duration: float, tracks: int, cancel: threading.Event | None = None) -> list[list[float]]:
    """How loud each of the first two sound tracks is over time: evenly spread values from 0 to 1 for the whole clip."""
    tracks = min(2, tracks)
    if duration <= 0 or tracks < 1 or shutil.which("ffmpeg") is None:
        return []
    rate = 8000 if duration < 600 else 2000
    mono = f"aresample={rate}:async=1:first_pts=0,aformat=sample_fmts=s16:channel_layouts=mono"
    if tracks == 2:
        graph = f"[0:a:0]{mono}[a];[0:a:1]{mono}[b];[a][b]amerge=inputs=2[out]"
    else:
        graph = f"[0:a:0]{mono}[out]"
    process = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-filter_complex", graph, "-map", "[out]", "-f", "s16le", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **sysinfo.no_window_kwargs(),
    )  # fmt: skip
    count = max(1, min(_MOST_PEAKS, int(duration * _PEAKS_PER_SECOND)))
    block = max(1, round(duration * rate / count))  # samples of one track that make up one value
    shapes: list[list[float]] = [[] for _ in range(tracks)]
    assert process.stdout is not None
    try:
        size = block * tracks * 2
        while len(shapes[0]) < count:
            if cancel is not None and cancel.is_set():
                return []
            data = process.stdout.read(size)
            if len(data) < tracks * 2:
                break
            samples = array.array("h", data[: len(data) // (tracks * 2) * (tracks * 2)])
            if sys.byteorder == "big":
                samples.byteswap()
            for track, shape in enumerate(shapes):
                own = samples[track::tracks]
                shape.append(max(max(own), -min(own)) / 32768.0)
    finally:
        process.kill()
        process.stdout.close()
        process.wait()
    for shape in shapes:
        shape.extend([0.0] * (count - len(shape)))  # the sound may end before the picture does
    return shapes
