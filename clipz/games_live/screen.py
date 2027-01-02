"""Watches the screen for pictures that the player has picked: the way into every game that tells other programs nothing.

The player cuts a cue out of one of their own clips, such as a kill icon, a medal or the word VICTORY. While the game
runs, a second and very small capture takes four pictures a second, and ffmpeg's find_rect looks for the cue around the
place where it was cut out. Python only reads what ffmpeg prints, so this costs a few percent of one processor core.
"""

from __future__ import annotations

import math
import re
import secrets
import statistics
import subprocess
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from .. import ffbuffer, linux_capture, recorder, sysinfo
from ..config import data_dir, load_config
from ..tools import probe_media
from . import Cue, configured_games, settings_for
from .base import Source

_RATE = 4  # pictures a second
_LINES = 1080  # a cue from a larger clip is made smaller, because the search would only take longer
_PIXELS = 8000  # so is a cue with more pixels than this, such as a banner
_SMALLEST = 10  # pixels; there is nothing to recognise in less
_FLAT = 8.0  # how much the brightness has to vary, as a standard deviation
_AROUND = (0.10, 0.12)  # how far a cue may move, as parts of the screen's width and height. Kill feeds scroll.
_AT_ONCE = 3  # so many of the same are told apart, for kill feeds that show several kills
_GONE = 1.5  # seconds until something is gone. Games let their signs flicker and fade.
_SLICE = 3600  # seconds after which the capture starts again, so that a crash of Clipz never leaves one behind for long


# ------------------------------------------------------------------ cues


def cues_folder() -> Path:
    return data_dir() / "cues"


def make_cue(clip: Path, seconds: float, area: tuple[float, float, float, float], name: str) -> Cue:
    """Cut a cue out of a clip. Raises ValueError with a sentence for the player when that can't work."""
    media = probe_media(clip)
    if not (media.width and media.height):
        raise ValueError("Clipz can't read this clip.")
    x, y = (min(whole - 1, max(0, round(part * whole))) for part, whole in zip(area[:2], (media.width, media.height)))
    width = min(media.width - x, round(area[2] * media.width))
    height = min(media.height - y, round(area[3] * media.height))
    if min(width, height) < _SMALLEST:
        raise ValueError("This area is too small to be recognised. Draw a larger box.")
    scale = min(1.0, _LINES / media.height, math.sqrt(_PIXELS / (width * height)))
    size = f"{max(_SMALLEST, round(width * scale))}:{max(_SMALLEST, round(height * scale))}"
    folder = cues_folder()
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "cue"
    picture = folder / f"{slug}-{secrets.token_hex(4)}.png"
    graph = f"[0:v]crop={width}:{height}:{x}:{y},scale={size},format=rgb24,split[a][b];[b]format=gray[grey]"
    result = _run(
        "-ss", f"{max(0.0, min(seconds, media.duration_sec - 0.1)):.3f}", "-i", str(clip.absolute()), "-filter_complex", graph,
        "-map", "[a]", "-frames:v", "1", "-update", "1", str(picture), "-map", "[grey]", "-frames:v", "1", "-f", "rawvideo", "-",
    )  # fmt: skip
    if not (result and result.returncode == 0 and result.stdout and picture.is_file()):
        picture.unlink(missing_ok=True)
        raise ValueError("Clipz could not cut a picture out of this clip.")
    if statistics.pstdev(result.stdout) < _FLAT:
        picture.unlink(missing_ok=True)
        raise ValueError("This area is nearly one colour. Draw the box around a clear shape or word.")
    exact = (x / media.width, y / media.height, width / media.width, height / media.height)
    return Cue(name.strip() or "Cue", picture.name, exact)


def forget_cue(cue: Cue) -> None:
    """Delete the picture of a cue that the player has removed."""
    picture = cues_folder() / cue.image
    if picture.parent == cues_folder():
        picture.unlink(missing_ok=True)


def forget_unused(cfg: dict[str, Any]) -> None:
    """Delete the pictures that no game uses any more. Called once the settings are saved, because undoing needs them."""
    used = {cue.image for game in configured_games(cfg) for cue in settings_for(cfg, game).cues}
    for picture in cues_folder().glob("*.png"):
        if picture.name not in used:
            picture.unlink(missing_ok=True)


def test_cue(
    cue: Cue, clip: Path, progress: Callable[[float], None] | None = None, stopped: Callable[[], bool] | None = None
) -> list[float]:
    """The seconds at which the cue appears in a clip. Raises ValueError with a sentence for the player."""
    duration = probe_media(clip).duration_sec
    if not duration:
        raise ValueError("Clipz can't read this clip.")
    with tempfile.TemporaryDirectory(prefix="clipz-cue-") as folder:
        chain = _search(0, cue, _needle(cue, Path(folder, "0.pgm")))
        source = ["-i", str(clip.absolute())]
        command, extra = sysinfo.background_command(_ffmpeg(source, [f"fps={_RATE}"], [chain]))
        found, finds, last = [], _Finds(1), ""
        with subprocess.Popen(command, cwd=folder, **_PIPES, **extra) as process:
            try:
                for line in process.stdout or ():
                    if stopped and stopped():
                        return found
                    found += [at for _number, at in finds.hear(line)]
                    if progress and line.startswith("frame:"):
                        progress(min(1.0, finds.at / duration))
                    last = line if finds.at < 0 else ""
            finally:
                process.kill()
        if finds.at < 0:
            raise ValueError(_why(last))
        return found


test_cue.__test__ = False  # type: ignore[attr-defined]  # pytest would take it for a test


# ------------------------------------------------------------------ the search

_PIPES: dict[str, Any] = {
    "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
    "text": True, "encoding": "utf-8", "errors": "replace",
}  # fmt: skip


def _run(*arguments: str) -> subprocess.CompletedProcess[bytes] | None:
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *arguments]
    try:
        return subprocess.run(command, capture_output=True, timeout=30.0, check=False, **sysinfo.no_window_kwargs())
    except (OSError, subprocess.SubprocessError):
        return None


def _why(last_words: str) -> str:
    """A sentence for the player about a search that never began."""
    if not ffbuffer.ffmpeg_path():
        return f"ffmpeg was not found. {sysinfo.ffmpeg_install_hint()}"
    if not ffbuffer.ffmpeg_has_filter("find_rect"):
        return "This ffmpeg can't compare pictures, because it was built without find_rect. Install a complete one."
    return f"Clipz could not look for the picture: {last_words.strip() or 'ffmpeg has stopped'}"


def _needle(cue: Cue, target: Path) -> tuple[int, int]:
    """Turn the picture of a cue into the grey one that find_rect needs, and return its width and height."""
    picture = cues_folder() / cue.image
    grey = "scale=out_color_matrix=bt709,format=yuv444p,extractplanes=y"  # the brightness as videos store it
    result = _run("-i", str(picture), "-vf", grey, "-frames:v", "1", "-f", "image2", "-update", "1", "-c:v", "pgm", str(target))
    size = re.match(rb"P5\s+(\d+)\s+(\d+)\s", target.read_bytes()[:40]) if target.is_file() else None
    if not (result and size):
        raise ValueError(f"The picture for “{cue.name}” is missing. Show Clipz again what to look for.")
    return int(size[1]), int(size[2])


def _search(number: int, cue: Cue, size: tuple[int, int]) -> str:
    """The filters that look for a cue. They print cue=<number> for every picture and hit=<number> for every find."""
    spans = []
    for start, length, pixels, around in zip(cue.area[:2], cue.area[2:], size, _AROUND):
        margin = max(length, around)
        first, last = max(0.0, start - margin), min(1.0, start + length + margin)
        wide = max(pixels + 2, (last - first) * pixels / length)  # measured in the pixels of the cue
        spans.append((f"{last - first:.6f}", f"{first:.6f}", 2 * math.ceil(wide / 2 - 0.01)))
    (across, left, width), (down, top, height) = spans
    levels = 1  # how often find_rect may halve the picture to be quicker, as long as something is left of its shape
    while levels < 5 and min(size) >> levels >= 6 and size[0] * size[1] >> 2 * levels >= 170:
        levels += 1
    most = 0.36 - 0.28 * cue.strictness  # 0 is the same picture, 1 has nothing in common with it

    def tell(key: str) -> str:
        return f"metadata=mode=add:key={key}:value={number},metadata=mode=print:key={key}:file=-:direct=1"

    find = f"find_rect=object={number}.pgm:threshold={most:.3f}:mipmaps={levels}:discard=1,{tell('hit')}"
    hide = "cover_rect=mode=blur,metadata=mode=delete"  # so that the next search finds another one
    window = f"crop=iw*{across}:ih*{down}:iw*{left}:ih*{top},scale={width}:{height},format=gray,format=yuvj420p"
    return ",".join([window, tell("cue"), *[find, hide] * (_AT_ONCE - 1), find])


def _ffmpeg(source: Sequence[str], filters: Sequence[str], chains: Sequence[str]) -> list[str]:
    pads = "".join(f"[in{number}]" for number in range(len(chains)))
    graph = [f"[0:v]{','.join([*filters, f'split={len(chains)}'])}{pads}"]
    graph += [f"[in{number}]{chain}[out{number}]" for number, chain in enumerate(chains)]
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats", "-nostdin", *source, "-filter_complex", ";".join(graph)]
    for number in range(len(chains)):
        command += ["-map", f"[out{number}]", "-f", "null", "-"]
    return command


class _Finds:
    """Understands what the search prints, and tells when something has appeared. While it stays, it counts once."""

    def __init__(self, cues: int, *, live: bool = False) -> None:
        self.at = -1.0  # the moment of the latest picture
        self._live = live
        self._looks: list[deque[list[float]]] = [deque() for _ in range(cues)]  # [moment, how many there were]

    def hear(self, line: str) -> Iterator[tuple[int, float]]:
        """(number of the cue, moment) of everything that is new."""
        key, _, value = line.strip().partition("=")
        if key.startswith("frame:"):
            self.at = time.time() if self._live else float(key.rpartition(":")[2])
        elif key == "cue":
            looks = self._looks[int(value)]
            while looks and self.at - looks[0][0] > _GONE:
                looks.popleft()
            looks.append([self.at, 0])
        elif key == "hit":
            *before, now = self._looks[int(value)]
            now[1] += 1
            # While a game runs, what is there at the first look is not new.
            if now[1] > max((count for _at, count in before), default=_AT_ONCE if self._live else 0):
                yield int(value), self.at


# ------------------------------------------------------------------ while a game runs


def _ways(cfg: dict[str, Any]) -> list[tuple[list[str], list[str], list[str]]]:
    """(program that captures, if ffmpeg can't; input for ffmpeg; its first filters) of what may work here, best first."""
    rec = cfg.get("recorder", {})
    width, height = ffbuffer.capture_size(rec)
    if not width or not height or width > 1280 or height > 720:
        width, height = 1280, 720
    size = f"{width}x{height}"
    piped = ["-fflags", "nobuffer", "-flags", "low_delay", "-threads", "1", "-analyzeduration", "0", "-probesize", "32768"]
    if sysinfo.IS_LINUX and recorder.uses_gsr(cfg):
        command = ["gpu-screen-recorder", "-w", str(rec.get("capture_target", "screen")), "-f", str(_RATE), "-c", "flv"]
        command += ["-cursor", "no", "-s", size]
        return [(command, [*piped, "-f", "flv", "-i", "pipe:0"], [])]
    calm = {**cfg, "recorder": {
        **rec, "resolution": size, "fps": _RATE, "capture_cursor": False, "audio_tracks": [], "quality": "4000",
    }}
    ways: list[tuple[list[str], list[str], list[str]]] = []
    for method in ffbuffer.capture_methods(cfg):
        if method in ("qt_wayland", linux_capture.PORTAL):
            continue  # a second capture would ask the user again which screen to share
        if method == linux_capture.KDE:
            plain = [word for word in linux_capture.build_command(calm, method) if word != "--raw"]
            ways.append(([*plain, "--raw"], [*piped, "-f", "matroska", "-i", "pipe:0"], []))
            continue
        if method == "screencapturekit":
            ways.append((ffbuffer.build_helper_command(calm), [*piped, "-f", "matroska", "-i", "pipe:0"], []))
        else:
            source, filters = ffbuffer._video_input(method, calm)
            if method != "avfoundation":  # AVFoundation already scales to the configured box.
                fit = f"scale=w='min(iw,{width})':h='min(ih,{height})':force_original_aspect_ratio=decrease"
                filters = [*filters, f"fps={_RATE}", fit]
            ways.append(([], source, filters))
    return ways


class Listener(Source):
    _TRY_AGAIN = 5.0

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._programs: list[subprocess.Popen[Any]] = []
        self._starting = threading.Lock()

    def listen(self) -> None:
        cfg = load_config()
        if sysinfo.IS_LINUX and cfg.get("recorder", {}).get("capture_target") == "portal":
            self.problem = "To look for pictures, Clipz has to record a whole monitor. Choose one in the recording settings."
            return
        with tempfile.TemporaryDirectory(prefix="clipz-cues-", ignore_cleanup_errors=True) as folder:
            cues, chains, missing = [], [], ""
            for cue in (each for each in self.settings.cues if each.on):
                try:
                    chains.append(_search(len(chains), cue, _needle(cue, Path(folder, f"{len(chains)}.pgm"))))
                    cues.append(cue)
                except ValueError as exc:
                    self.problem = missing = str(exc)
            ways = _ways(cfg) if cues else []
            if cues and not ways:
                self.problem = "Clipz can only look for pictures on this desktop with gpu-screen-recorder."
            while ways and not self.stopping.is_set():
                capture, source, filters = ways[0]
                search = _ffmpeg(["-t", str(_SLICE), *source], filters, chains)
                failure = self._watch([*([capture] if capture else []), search], folder, cues, missing)
                if failure and not self.stopping.is_set():
                    self.problem = failure
                    ways.append(ways.pop(0))
                self.stopping.wait(self._TRY_AGAIN if failure else 0.0)

    def _watch(self, commands: list[list[str]], folder: str, cues: list[Cue], missing: str) -> str:
        """Look at the screen until the capture ends. Returns a sentence when it never showed anything."""
        finds, last = _Finds(len(cues), live=True), ""
        try:
            for command in commands:
                self._start(command, folder, last=command is commands[-1])
            for line in (self._programs[-1].stdout or ()) if self._programs else ():
                for number, at in finds.hear(line):
                    self.play("cue", at=at, label=cues[number].name)
                if finds.at > 0:
                    self.heard_at, self.problem = finds.at, missing
                else:
                    last = line
        except OSError as exc:
            last = str(exc)
        finally:
            self._end()
        return "" if finds.at > 0 else _why(last)

    def _start(self, command: list[str], folder: str, *, last: bool) -> None:
        with self._starting:
            if self.stopping.is_set():
                return
            pipes = dict(_PIPES) if last else {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL}
            if self._programs:
                pipes["stdin"] = self._programs[-1].stdout
            self._programs.append(subprocess.Popen(command, cwd=folder, **pipes, **sysinfo.no_window_kwargs()))
            if len(self._programs) > 1 and self._programs[-2].stdout:
                self._programs[-2].stdout.close()  # only ffmpeg reads it, so that the capture notices when ffmpeg ends

    def _end(self) -> None:
        with self._starting:
            programs, self._programs = self._programs, []
        for program in reversed(programs):
            program.terminate()
            try:
                program.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                program.kill()
                program.wait()
            for pipe in (program.stdin, program.stdout):
                if pipe:
                    pipe.close()

    def stop(self) -> None:
        super().stop()
        with self._starting:
            for program in self._programs:
                program.terminate()
