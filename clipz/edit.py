"""An edit: which parts of a clip stay, how they look and sound, and the ffmpeg run that makes a new file of it.

The clip itself is never changed. Times in an Edit are seconds in the original clip, so cutting something out at the
start never moves a text or a medal further back. Nothing here touches Qt: whoever exports draws the texts.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from . import ffbuffer, sysinfo
from .tools import MediaInfo, probe_media, trim_clip

MIN_PART = 0.1  # seconds; anything shorter can't be grabbed on the timeline
SPEEDS = (0.25, 0.5, 1.0, 1.5, 2.0, 4.0)
SHAPES: dict[str, tuple[int, int] | None] = {
    "": None,  # as recorded
    "16:9": (16, 9),
    "9:16": (9, 16),
    "1:1": (1, 1),
    "4:5": (4, 5),
}
MAX_ZOOM = 5.0
GIF_SECONDS = 30.0  # a longer GIF takes hundreds of megabytes of memory to make and nobody can open it
_MUSIC_ENDS_IN = 1.5  # seconds over which music fades at the end instead of breaking off
_EPS = 1e-3

Box = tuple[float, float, float, float]  # x, y, width, height


class Cancelled(Exception):
    """The export was stopped on purpose."""


# ------------------------------------------------------------------ what an edit is made of


@dataclass
class Part:
    """A stretch of the clip that stays."""

    start: float
    end: float
    speed: float = 1.0
    zoom: float = 1.0
    x: float = 0.5  # the middle of what is shown, 0 to 1
    y: float = 0.5
    path: str = ""  # from another file, when clips are joined

    def seconds(self) -> float:
        """How long it lasts in the finished clip."""
        return max(0.0, self.end - self.start) / self.speed


@dataclass
class Caption:
    """A text on the picture."""

    text: str
    start: float
    end: float
    x: float = 0.5  # its middle, 0 to 1
    y: float = 0.84
    size: float = 0.075  # height of a line compared to the shorter side of the picture
    style: str = "outline"  # outline, box or plain
    color: str = "#ffffff"


@dataclass
class Music:
    path: str
    volume: float = 0.35
    start: float = 0.0  # where in the song it begins


@dataclass
class Edit:
    """Everything the player changed about one clip."""

    duration: float
    parts: list[Part] = field(default_factory=list)
    captions: list[Caption] = field(default_factory=list)
    shape: str = ""  # a key of SHAPES
    fill: bool = True  # the picture fills the shape; otherwise all of it is shown over a blurred copy
    volumes: list[float] = field(default_factory=list)  # one per sound track, 1 is as recorded; missing means 1
    music: Music | None = None
    fade_in: float = 0.0
    fade_out: float = 0.0

    def __post_init__(self) -> None:
        self.duration = max(0.0, float(self.duration))
        if not self.parts:
            self.parts = [Part(0.0, self.duration)]

    # -------------------------------------------------------------- cutting

    def part_at(self, at: float) -> int | None:
        """The part that is playing at `at`, or None in a removed area."""
        for index, part in enumerate(self.parts):
            if part.start - _EPS <= at < part.end - _EPS:
                return index
        last = self.parts[-1]
        return len(self.parts) - 1 if abs(at - last.end) <= _EPS else None

    def nearest(self, at: float) -> int:
        """The part at `at`, or the one closest to it."""
        here = self.part_at(at)
        if here is not None:
            return here
        return min(
            range(len(self.parts)),
            key=lambda index: min(abs(self.parts[index].start - at), abs(self.parts[index].end - at)),
        )

    def split(self, at: float) -> bool:
        """Cut the part at `at` in two, so that each side can be changed on its own."""
        index = self.part_at(at)
        if index is None:
            return False
        part = self.parts[index]
        if at - part.start < MIN_PART or part.end - at < MIN_PART:
            return False
        self.parts[index : index + 1] = [replace(part, end=at), replace(part, start=at)]
        return True

    def remove(self, index: int) -> bool:
        """Leave a part out. The last one always stays: a clip of nothing can't be saved."""
        if len(self.parts) < 2 or not 0 <= index < len(self.parts):
            return False
        del self.parts[index]
        return True

    def start_at(self, at: float) -> None:
        """Begin here: everything before `at` is left out."""
        at = max(0.0, min(at, self.duration - MIN_PART))
        kept = [part for part in self.parts if part.end - at >= MIN_PART]
        if not kept:  # everything that was kept lies before this point, so keep what follows instead
            kept = [replace(self.parts[-1], end=self.duration)]
        self.parts = [replace(kept[0], start=at), *kept[1:]]

    def end_at(self, at: float) -> None:
        """End here: everything after `at` is left out."""
        at = min(self.duration, max(at, MIN_PART))
        kept = [part for part in self.parts if at - part.start >= MIN_PART]
        if not kept:
            kept = [replace(self.parts[0], start=0.0)]
        self.parts = [*kept[:-1], replace(kept[-1], end=at)]

    def move_edge(self, index: int, edge: str, at: float) -> float:
        """Drag the start or the end of a part. It stops at its neighbours. Returns where it ended up."""
        part = self.parts[index]
        if edge == "start":
            lowest = self.parts[index - 1].end if index else 0.0
            part.start = max(lowest, min(at, part.end - MIN_PART))
            return part.start
        highest = self.parts[index + 1].start if index + 1 < len(self.parts) else self.duration
        part.end = min(highest, max(at, part.start + MIN_PART))
        return part.end

    def gaps(self) -> list[tuple[float, float]]:
        """The areas that are left out, in order."""
        found, reached = [], 0.0
        for part in self.parts:
            if part.start - reached > _EPS:
                found.append((reached, part.start))
            reached = max(reached, part.end)
        if self.duration - reached > _EPS:
            found.append((reached, self.duration))
        return found

    def restore(self, at: float) -> bool:
        """Bring back the removed area around `at`."""
        for start, end in self.gaps():
            if start <= at <= end:
                before = next((part for part in self.parts if abs(part.end - start) <= _EPS), None)
                if before is not None:
                    before.end = end
                else:
                    self.parts[0].start = start
                return True
        return False

    def restore_all(self) -> None:
        """The whole clip again, in one piece. Text, sound and shape stay."""
        self.parts = [Part(0.0, self.duration)]

    def keep_only(self, moments: Iterable[float], before: float = 4.0, after: float = 2.5) -> bool:
        """Leave only the stretches around `moments`, such as the kills in a clip."""
        spans: list[list[float]] = []
        for moment in sorted(moments):
            start, end = max(0.0, moment - before), min(self.duration, moment + after)
            if end - start < MIN_PART:
                continue
            if spans and start - spans[-1][1] < 1.0:  # leaving out less than a second is only a stutter
                spans[-1][1] = max(spans[-1][1], end)
            else:
                spans.append([start, end])
        if not spans:
            return False
        self.parts = [Part(start, end) for start, end in spans]
        return True

    def slow_down(self, moment: float, before: float = 0.7, after: float = 0.9, speed: float = 0.5) -> bool:
        """Show the stretch around `moment` in slow motion."""
        index = self.part_at(moment)
        if index is None:
            return False
        part = self.parts[index]
        self.split(max(part.start, moment - before))
        self.split(min(part.end, moment + after))
        self.parts[self.nearest(moment)].speed = speed
        return True

    # -------------------------------------------------------------- time in the finished clip

    def length(self) -> float:
        return sum(part.seconds() for part in self.parts)

    def to_output(self, at: float) -> float | None:
        """When the moment `at` is seen in the finished clip, or None if it is left out."""
        passed = 0.0
        for part in self.parts:
            if part.start - _EPS <= at <= part.end + _EPS:
                return passed + min(max(0.0, at - part.start), part.end - part.start) / part.speed
            passed += part.seconds()
        return None

    def shown_until(self, at: float) -> float:
        """How much of the finished clip has passed when playback reaches `at`, also inside a removed area."""
        return sum(max(0.0, min(at, part.end) - part.start) / part.speed for part in self.parts)

    def next_kept(self, at: float) -> float | None:
        """`at` itself while it is kept, otherwise where the next part starts. None after the last one."""
        for part in self.parts:
            if at < part.end - _EPS:
                return max(at, part.start)
        return None

    def spans(self, start: float, end: float) -> list[tuple[float, float]]:
        """When the stretch from `start` to `end` is seen in the finished clip."""
        found: list[tuple[float, float]] = []
        passed = 0.0
        for part in self.parts:
            low, high = max(start, part.start), min(end, part.end)
            if high - low > _EPS:
                begin = passed + (low - part.start) / part.speed
                finish = passed + (high - part.start) / part.speed
                if found and begin - found[-1][1] <= _EPS:
                    found[-1] = (found[-1][0], finish)
                else:
                    found.append((begin, finish))
            passed += part.seconds()
        return found

    def moved_marks(self, marks: Iterable[tuple[float, str]]) -> list[tuple[float, str]]:
        """Where the plays of the original clip are in the finished one."""
        return [(moved, label) for at, label in marks if (moved := self.to_output(at)) is not None]

    # -------------------------------------------------------------- questions the app asks

    def only_cuts(self) -> bool:
        """True while picture and sound are as recorded, whatever was left out."""
        return (
            all(part.speed == 1.0 and part.zoom == 1.0 and not part.path for part in self.parts)
            and not self.shown_captions()
            and not self.shape
            and all(abs(volume - 1.0) < 0.005 for volume in self.volumes)
            and self.music is None
            and not self.fade_in
            and not self.fade_out
        )

    def is_trim(self) -> bool:
        """One stretch of the clip with nothing changed: that can be copied without any loss."""
        return self.only_cuts() and len(self.parts) == 1

    def untouched(self) -> bool:
        return self.only_cuts() and not self.captions and len(self.parts) == 1 and not self.gaps()

    def shown_captions(self) -> list[Caption]:
        return [caption for caption in self.captions if caption.text.strip()]

    def volume(self, track: int) -> float:
        return self.volumes[track] if track < len(self.volumes) else 1.0

    def set_volume(self, track: int, volume: float) -> None:
        while len(self.volumes) <= track:
            self.volumes.append(1.0)
        self.volumes[track] = max(0.0, min(2.0, volume))

    # -------------------------------------------------------------- remembering it

    def to_json(self) -> str:
        """For the library. "" when there is nothing to remember."""
        if self.untouched():
            return ""
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str, duration: float) -> Edit:
        """An edit from the library. Whatever can't be used is left out, so an odd entry never locks a clip."""
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        parts: list[Part] = []
        for part in _objects(Part, data.get("parts")):
            part.start, part.end = max(0.0, part.start), min(duration, part.end)
            part.speed = min(SPEEDS[-1], max(SPEEDS[0], part.speed))
            part.zoom = min(MAX_ZOOM, max(1.0, part.zoom))
            part.x, part.y = min(1.0, max(0.0, part.x)), min(1.0, max(0.0, part.y))
            if part.end - part.start >= MIN_PART - _EPS and (not parts or part.start >= parts[-1].end - _EPS):
                parts.append(part)
        music = _objects(Music, [data.get("music")])
        shape = data.get("shape")
        volumes = data.get("volumes")
        return cls(
            duration=duration,
            parts=parts,
            captions=[each for each in _objects(Caption, data.get("captions")) if each.end > each.start],
            shape=shape if shape in SHAPES else "",
            fill=bool(data.get("fill", True)),
            volumes=[min(2.0, max(0.0, _number(each, 1.0))) for each in volumes] if isinstance(volumes, list) else [],
            music=music[0] if music and music[0].path else None,
            fade_in=min(5.0, max(0.0, _number(data.get("fade_in"), 0.0))),
            fade_out=min(5.0, max(0.0, _number(data.get("fade_out"), 0.0))),
        )

    def copy(self) -> Edit:
        return replace(
            self,
            parts=[replace(part) for part in self.parts],
            captions=[replace(caption) for caption in self.captions],
            volumes=list(self.volumes),
            music=replace(self.music) if self.music else None,
        )


def _number(value: Any, otherwise: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return otherwise
    return number if math.isfinite(number) else otherwise


def _objects(kind: type, entries: Any) -> list[Any]:
    """Dataclass objects from stored dictionaries. An entry with a missing or odd value is skipped."""
    found = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        values = {}
        try:
            for each in fields(kind):
                if each.name in entry:
                    value = entry[each.name]
                    values[each.name] = str(value) if each.type == "str" else float(value)
            made = kind(**values)
        except (TypeError, ValueError):
            continue
        if all(math.isfinite(value) for value in values.values() if isinstance(value, float)):
            found.append(made)
    return found


def joined(clips: Sequence[tuple[Path, float, float]]) -> Edit:
    """Several clips in one: (file, start, end) in the order in which they should play."""
    return Edit(0.0, [Part(start, end, path=str(path)) for path, start, end in clips if end - start >= MIN_PART])


# ------------------------------------------------------------------ the picture


def _even(value: float) -> int:
    return max(2, int(round(value / 2.0)) * 2)


def canvas_size(shape: str, width: int, height: int, lines: int = 0) -> tuple[int, int]:
    """The finished picture's size. `lines` limits its shorter side: 1080 means what everybody calls 1080p."""
    width, height = max(2, width), max(2, height)
    ratio = SHAPES.get(shape) or (width, height)
    short = min(width, height)
    if lines:
        short = min(short, lines)
    if ratio[0] >= ratio[1]:
        return _even(short * ratio[0] / ratio[1]), _even(short)
    return _even(short), _even(short * ratio[1] / ratio[0])


def view(width: float, height: float, canvas: tuple[float, float], part: Part, fill: bool) -> tuple[Box, Box]:
    """What is seen of a picture of `width` x `height`, and where on the canvas it goes.

    The preview and the export both use this, so what you see is what you get.
    """
    across, down = canvas[0] / width, canvas[1] / height
    scale = (max(across, down) if fill else min(across, down)) * max(1.0, part.zoom)
    seen_w, seen_h = min(width, canvas[0] / scale), min(height, canvas[1] / scale)
    left = min(max(0.0, part.x * width - seen_w / 2), width - seen_w)
    top = min(max(0.0, part.y * height - seen_h / 2), height - seen_h)
    shown_w, shown_h = seen_w * scale, seen_h * scale
    return (left, top, seen_w, seen_h), ((canvas[0] - shown_w) / 2, (canvas[1] - shown_h) / 2, shown_w, shown_h)


# ------------------------------------------------------------------ exporting


@dataclass(frozen=True)
class Output:
    """What kind of file to make."""

    kind: str = "video"  # video, gif or mp3
    max_mb: int = 0  # 0 is as large as it gets
    lines: int = 0  # shorter side of the picture, 0 is as recorded
    exact: bool = True  # for a plain trim: begin on this very frame, instead of copying without any loss
    gif_fps: int = 15
    gif_width: int = 480
    hw_accel: bool = True

    def suffix(self) -> str:
        return {"gif": ".gif", "mp3": ".mp3"}.get(self.kind, ".mp4")


# Bits that each pixel of a frame needs before fast game footage falls apart into blocks.
_BITS_PER_PIXEL = 0.045

Paint = Callable[[Caption, int, int, Path], "tuple[int, int] | None"]
"""Draws a caption for a picture of the given size into a transparent PNG and says where that belongs."""


def copies(edit: Edit, output: Output) -> bool:
    """Whether the recorded data can be copied as it is: done in a moment and without any loss."""
    return edit.is_trim() and output.kind == "video" and not output.exact and not output.max_mb and not output.lines


def _tempo(speed: float) -> str:
    """atempo only goes down to half speed, so slower takes several steps."""
    steps = []
    while speed < 0.5 - 1e-9:
        steps.append("atempo=0.5")
        speed /= 0.5
    if abs(speed - 1.0) > 1e-6:
        steps.append(f"atempo={speed:.6f}")
    return ",".join(steps)


@dataclass
class _Plan:
    """One ffmpeg run, before it is known how the result is encoded."""

    inputs: list[str]
    graph: str
    video: str
    audio: str
    seconds: float


def _picture(index: int, part: Part, info: MediaInfo, canvas: tuple[int, int], fps: float, fill: bool) -> list[str]:
    """The filters that turn the picture of one part into [v<index>] with the size of the canvas."""
    width, height = info.width or canvas[0], info.height or canvas[1]
    seen, shown = view(width, height, canvas, part, fill)
    first = [f"setpts=PTS/{part.speed:.6f}"] if part.speed != 1.0 else []
    first += [f"fps={fps:g}:start_time=0", f"trim=duration={part.seconds():.6f}"]
    look = []
    if seen[2] < width - 1 or seen[3] < height - 1:
        crop_w, crop_h = min(width, _even(seen[2])), min(height, _even(seen[3]))
        left, top = min(int(seen[0]), width - crop_w), min(int(seen[1]), height - crop_h)
        look.append(f"crop={crop_w}:{crop_h}:{left}:{top}")
    shown_w, shown_h = _even(shown[2]), _even(shown[3])
    covers = shown_w >= canvas[0] - 2 and shown_h >= canvas[1] - 2
    if covers:
        if look or (width, height) != canvas:
            look.append(f"scale={canvas[0]}:{canvas[1]}")
        return [f"[{index}:v:0]{','.join([*first, *look, 'setsar=1', 'format=yuv420p'])}[v{index}]"]
    small_w, small_h = _even(canvas[0] / 14), _even(canvas[1] / 14)
    left, top = _even((canvas[0] - shown_w) / 2) if shown_w < canvas[0] - 2 else 0, (
        _even((canvas[1] - shown_h) / 2) if shown_h < canvas[1] - 2 else 0
    )
    return [
        f"[{index}:v:0]{','.join([*first, 'split=2'])}[b{index}][f{index}]",
        f"[b{index}]scale={small_w}:{small_h}:force_original_aspect_ratio=increase,crop={small_w}:{small_h},"
        # The colour planes are half as large and need less blur. (drawbox would darken them four times over.)
        f"boxblur=lr=3:lp=2:cr=1:cp=2,lutyuv=y=16+(val-16)*0.58:u=128+(val-128)*0.58:v=128+(val-128)*0.58,"
        f"scale={canvas[0]}:{canvas[1]}:flags=bicubic,setsar=1[back{index}]",
        f"[f{index}]{','.join([*look, f'scale={shown_w}:{shown_h}', 'setsar=1'])}[front{index}]",
        f"[back{index}][front{index}]overlay={left}:{top},format=yuv420p[v{index}]",
    ]


_SOUND = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo"


def _sound(index: int, part: Part, tracks: int, edit: Edit) -> list[str]:
    """The filters that mix the sound tracks of one part into [a<index>]."""
    seconds = part.seconds()
    heard = [track for track in range(tracks) if edit.volume(track) > 0.004]
    if not heard:
        return [f"anullsrc=r=48000:cl=stereo,atrim=duration={seconds:.6f}[a{index}]"]
    lines, tempo = [], _tempo(part.speed)
    for track in heard:
        steps = [_SOUND, f"volume={edit.volume(track):.3f}", *([tempo] if tempo else [])]
        lines.append(f"[{index}:a:{track}]{','.join(steps)}[a{index}t{track}]")
    mix = f"amix=inputs={len(heard)}:duration=longest:normalize=0," if len(heard) > 1 else ""
    lines.append(f"{''.join(f'[a{index}t{track}]' for track in heard)}{mix}atrim=duration={seconds:.6f}[a{index}]")
    return lines


def _plan(
    source: Path, edit: Edit, media: dict[str, MediaInfo], canvas: tuple[int, int], fps: float,
    layers: Sequence[tuple[Caption, Path, int, int]], *, picture: bool = True, sound: bool = True,
) -> _Plan:  # fmt: skip
    inputs: list[str] = []
    graph: list[str] = []
    length = edit.length()
    with_sound = sound and (
        edit.music is not None
        or any(edit.volume(track) > 0.004 for info in media.values() for track in range(info.audio_tracks))
    )
    for index, part in enumerate(edit.parts):
        path = part.path or str(source)
        inputs += ["-ss", f"{part.start:.3f}", "-t", f"{part.end - part.start:.3f}", "-i", path]
        if picture:
            graph += _picture(index, part, media[path], canvas, fps, edit.fill)
        if with_sound:
            graph += _sound(index, part, media[path].audio_tracks, edit)
    count = len(edit.parts)
    video, audio = ("v0" if picture else ""), ("a0" if with_sound else "")
    if count > 1:
        pads = "".join((f"[v{i}]" if picture else "") + (f"[a{i}]" if with_sound else "") for i in range(count))
        ends = ("[vj]" if picture else "") + ("[aj]" if with_sound else "")
        graph.append(f"{pads}concat=n={count}:v={int(picture)}:a={int(with_sound)}{ends}")
        video, audio = ("vj" if picture else ""), ("aj" if with_sound else "")

    if picture:
        for number, (caption, image, left, top) in enumerate(layers):
            spans = edit.spans(caption.start, caption.end)
            if not spans:
                continue
            when = "+".join(f"between(t,{start:.3f},{end - 0.001:.3f})" for start, end in spans)
            entry = inputs.count("-i")
            inputs += ["-i", str(image)]
            graph.append(f"[{video}][{entry}:v:0]overlay={left}:{top}:enable='{when}'[c{number}]")
            video = f"c{number}"
        fades = []
        if edit.fade_in:
            fades.append(f"fade=t=in:st=0:d={edit.fade_in:.2f}")
        if edit.fade_out:
            fades.append(f"fade=t=out:st={max(0.0, length - edit.fade_out):.3f}:d={edit.fade_out:.2f}")
        if fades:
            graph.append(f"[{video}]{','.join(fades)}[vf]")
            video = "vf"

    if with_sound:
        steps = []
        if edit.music is not None:
            entry = inputs.count("-i")
            inputs += ["-ss", f"{max(0.0, edit.music.start):.3f}", "-i", edit.music.path]
            ends = min(_MUSIC_ENDS_IN, length / 2)
            graph.append(
                f"[{entry}:a:0]{_SOUND},volume={edit.music.volume:.3f},atrim=duration={length:.6f},"
                f"afade=t=out:st={length - ends:.3f}:d={ends:.3f}[song]"
            )
            graph.append(f"[{audio}][song]amix=inputs=2:duration=first:normalize=0[as]")
            audio = "as"
        if edit.fade_in:
            steps.append(f"afade=t=in:st=0:d={edit.fade_in:.2f}")
        if edit.fade_out:
            steps.append(f"afade=t=out:st={max(0.0, length - edit.fade_out):.3f}:d={edit.fade_out:.2f}")
        steps.append("alimiter=limit=0.97:level=disabled")  # several sounds together must not crackle
        graph.append(f"[{audio}]{','.join(steps)}[am]")
        audio = "am"
    return _Plan(inputs, ";".join(graph), video, audio, length)


def _run(command: list[str], seconds: float, tell: Callable[[float], None], cancel: threading.Event | None) -> None:
    """Run ffmpeg and report how far it is, from 0 to 1. The game that may be running comes first."""
    options: dict[str, Any] = dict(sysinfo.no_window_kwargs())
    if os.name == "nt":
        options["creationflags"] = options.get("creationflags", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    elif shutil.which("nice"):
        command = ["nice", "-n", "8", *command]
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8",
            errors="replace", **options,
        )  # fmt: skip
        try:
            assert process.stdout is not None
            for line in process.stdout:
                if cancel is not None and cancel.is_set():
                    raise Cancelled
                key, _, value = line.partition("=")
                if key == "out_time_us" and value.strip().lstrip("-").isdigit():
                    tell(max(0.0, min(1.0, int(value) / 1_000_000 / max(0.1, seconds))))
            process.wait()
            if cancel is not None and cancel.is_set():
                raise Cancelled
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdout is not None:
                process.stdout.close()
        if process.returncode != 0:
            errors.seek(0)
            said = errors.read().decode("utf-8", "replace").strip()
            raise RuntimeError(said[-400:] or f"ffmpeg stopped with code {process.returncode}")


def _bit_rates(max_mb: int, seconds: float, with_sound: bool) -> tuple[int, int]:
    """Kilobits per second for picture and sound that stay under the limit."""
    total = max_mb * 8000.0 * 0.965 / max(0.5, seconds)
    sound = int(min(128.0, max(48.0, total * 0.12))) if with_sound else 0
    return max(80, int(total - sound)), sound


def _step_down(kbps: int, canvas: tuple[int, int], fps: float) -> tuple[int, float]:
    """The largest picture that still looks good at this bit rate: its shorter side and frames per second."""
    short = min(canvas)
    stretch = max(canvas) / short
    for lines, rate in ((short, fps), (1080, fps), (720, fps), (720, 30.0), (480, 30.0)):
        lines, rate = min(lines, short), min(rate, fps)
        if kbps * 1000 >= _BITS_PER_PIXEL * lines * lines * stretch * rate:
            return lines, rate
    return min(short, 360), min(fps, 30.0)


_X264 = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]


def export(
    source: Path,
    edit: Edit,
    target: Path,
    output: Output = Output(),
    *,
    paint: Paint | None = None,
    progress: Callable[[float], None] | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Make `target` out of `source`. Raises Cancelled when `cancel` is set, RuntimeError when ffmpeg can't do it.

    The result appears under its final name only once it is complete.
    """
    tell = progress or (lambda _share: None)
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("Exporting needs ffmpeg, which is not installed.")
    if copies(edit, output):
        part = edit.parts[0]
        return trim_clip(source, part.start, part.end, target, accurate=False)

    media: dict[str, MediaInfo] = {}
    for part in edit.parts:
        path = part.path or str(source)
        if path not in media:
            if not Path(path).is_file():
                raise FileNotFoundError(f"{Path(path).name} is no longer on disk.")
            media[path] = probe_media(Path(path))
    if edit.music is not None and not Path(edit.music.path).is_file():
        raise FileNotFoundError(f"The music file {Path(edit.music.path).name} is no longer on disk.")
    first = media[edit.parts[0].path or str(source)]
    fps = min(120.0, first.fps or 60.0)
    canvas = canvas_size(edit.shape, first.width or 1920, first.height or 1080, output.lines)

    with tempfile.TemporaryDirectory(prefix="clipz-export-") as folder:
        work = Path(folder)
        begin = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-stats_period", "0.25", "-progress", "pipe:1"]
        half_done = target.with_name(f".{target.stem}.part{target.suffix}")

        def layers(size: tuple[int, int]) -> list[tuple[Caption, Path, int, int]]:
            drawn = []
            for number, caption in enumerate(edit.shown_captions() if paint else []):
                image = work / f"text{number}-{size[0]}x{size[1]}.png"
                place = paint(caption, size[0], size[1], image) if paint else None
                if place is not None:
                    drawn.append((caption, image, place[0], place[1]))
            return drawn

        try:
            if output.kind == "mp3":
                plan = _plan(source, edit, media, canvas, fps, [], picture=False)
                if not plan.audio:
                    raise RuntimeError("There is no sound to save: every track is turned off.")
                _run([*begin, *plan.inputs, "-filter_complex", plan.graph, "-map", f"[{plan.audio}]",
                      "-c:a", "libmp3lame", "-b:a", "192k", str(half_done)], plan.seconds, tell, cancel)  # fmt: skip
            elif output.kind == "gif":
                wide = _even(min(output.gif_width, canvas[0]))
                size = (wide, _even(wide * canvas[1] / canvas[0]))
                plan = _plan(source, edit, media, size, min(fps, float(output.gif_fps)), layers(size), sound=False)
                graph = (
                    f"{plan.graph};[{plan.video}]split[g1][g2];[g1]palettegen=stats_mode=diff[p];"
                    "[g2][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle[gif]"
                )
                _run([*begin, *plan.inputs, "-filter_complex", graph, "-map", "[gif]", "-t", f"{GIF_SECONDS:g}",
                      "-loop", "0", str(half_done)], min(plan.seconds, GIF_SECONDS), tell, cancel)  # fmt: skip
            else:
                _export_video(source, edit, media, canvas, fps, output, layers, begin, half_done, work, tell, cancel)
            os.replace(half_done, target)
        finally:
            half_done.unlink(missing_ok=True)
    tell(1.0)
    return target


def _export_video(
    source: Path, edit: Edit, media: dict[str, MediaInfo], canvas: tuple[int, int], fps: float, output: Output,
    layers: Callable[[tuple[int, int]], list[tuple[Caption, Path, int, int]]], begin: list[str], target: Path,
    work: Path, tell: Callable[[float], None], cancel: threading.Event | None,
) -> None:  # fmt: skip
    end = ["-movflags", "+faststart", str(target)]
    if not output.max_mb:
        plan = _plan(source, edit, media, canvas, fps, layers(canvas))
        sound = ["-map", f"[{plan.audio}]", "-c:a", "aac", "-b:a", "192k"] if plan.audio else []
        inputs = [*begin, *plan.inputs, "-filter_complex", plan.graph, "-map", f"[{plan.video}]"]
        encoder = ffbuffer.choose_video_encoder("auto") if output.hw_accel else "libx264"
        if encoder != "libx264":
            kbps = max(2000, round(canvas[0] * canvas[1] * fps * 0.15 / 1000))
            hardware = ["-c:v", encoder, "-pix_fmt", "yuv420p", "-b:v", f"{kbps}k"]
            try:
                _run([*inputs, *hardware, *sound, *end], plan.seconds, tell, cancel)
                return
            except (RuntimeError, OSError):
                # A probe can succeed even when the driver refuses this size or runs out of sessions.
                if cancel is not None and cancel.is_set():
                    raise Cancelled
        _run([*inputs, *_X264, "-crf", "19", *sound, *end], plan.seconds, tell, cancel)
        return

    limit = output.max_mb * 1_000_000
    seconds, squeeze = edit.length(), 1.0
    with_sound = bool(_plan(source, edit, media, canvas, fps, [], picture=False).audio)
    for attempt in range(3):
        video_kbps, sound_kbps = _bit_rates(output.max_mb, seconds, with_sound)
        video_kbps = int(video_kbps * squeeze)
        lines, rate = _step_down(video_kbps, canvas, fps)
        size = canvas_size(edit.shape, *canvas, lines)
        texts = layers(size)
        encode = [*_X264, "-b:v", f"{video_kbps}k", "-maxrate", f"{int(video_kbps * 1.6)}k", "-bufsize",
                  f"{video_kbps * 3}k", "-passlogfile", str(work / "pass")]  # fmt: skip
        reached = attempt / 3  # a second try is rare; the bar never moves backwards because of it

        look = _plan(source, edit, media, size, rate, texts, sound=False)
        _run([*begin, *look.inputs, "-filter_complex", look.graph, "-map", f"[{look.video}]", *encode, "-pass", "1",
              "-f", "null", os.devnull], seconds, lambda done, low=reached: tell(max(low, done * 0.4)), cancel)  # fmt: skip
        full = _plan(source, edit, media, size, rate, texts)
        sound = ["-map", f"[{full.audio}]", "-c:a", "aac", "-b:a", f"{sound_kbps}k"] if full.audio else []
        _run([*begin, *full.inputs, "-filter_complex", full.graph, "-map", f"[{full.video}]", *encode, "-pass", "2",
              *sound, *end], seconds, lambda done, low=reached: tell(max(low, 0.4 + done * 0.6)), cancel)  # fmt: skip
        made = target.stat().st_size
        if made <= limit:
            return
        squeeze *= limit / made * 0.96
    raise RuntimeError(f"This is too long for {output.max_mb} MB. Cut it shorter or choose a larger limit.")
