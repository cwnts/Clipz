"""Replay buffer built on ffmpeg: a rolling ring of short segments that is stitched into a clip on demand.

This is what makes Clipz work on Windows (screen capture through ddagrab/gdigrab, audio through DirectShow), on macOS
(ScreenCaptureKit through the small clipz-audio helper, or ffmpeg's own AVFoundation capture) and on Linux (Clipz's own
recorder on Wayland, see linux_capture.py, or x11grab). Where that recorder can't encode on the graphics card, Linux
uses gpu-screen-recorder if it is installed (see recorder.py).

The daemon also runs a tiny loopback control server so the CLI, desktop app and auto-clip engine can ask the
daemon to save a clip, toggle continuous recording or take a screenshot (Windows has no process signals for this).
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import linux_capture, macos, qt_capture, sysinfo
from .config import cache_dir, expand_path, recorded_fps, runtime_dir
from .moments import clip_seconds, longest_buffer
from .tools import probe_media

SEGMENT_SECONDS = 2
_BUFFER_NAME = "buffer"
_NO_SCREEN = qt_capture.NO_SCREEN
_ASKS = ("qt_wayland", linux_capture.PORTAL)  # the desktop asks the user which screen to share
_SHARE_A_SCREEN = "Clipz was not allowed to see the screen. Start the recorder again and choose a screen to share."
_encoder_cache: dict[str, str] = {}

# Audio devices that capture what you hear (system audio) on Windows and macOS.
_LOOPBACK_HINTS = (
    "stereo mix", "virtual-audio-capturer", "what u hear", "wave out mix", "loopback", "cable output", "vb-audio",
    "blackhole", "soundflower", "vb-cable",
    # What Windows calls Stereo Mix in other languages.
    "stereomix", "mixage stéréo", "mezcla estéreo", "missaggio stereo", "mixagem estéreo", "miks stereo", "стерео микшер",
    "ステレオ ミキサー", "스테레오 믹스", "立体声混音", "立體聲混音",
)  # fmt: skip

_BT709 = "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"


# --------------------------------------------------------------------------------------------------
# ffmpeg discovery and command construction
# --------------------------------------------------------------------------------------------------


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def _run_quiet(cmd: list[str], timeout: float = 15.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, errors="ignore", timeout=timeout, check=False, **sysinfo.no_window_kwargs()
        )
    except (OSError, subprocess.SubprocessError):
        return None


def ffmpeg_has_filter(name: str) -> bool:
    result = _run_quiet(["ffmpeg", "-hide_banner", "-filters"])
    return bool(result and re.search(rf"\b{re.escape(name)}\b", result.stdout))


def list_dshow_audio_devices() -> list[str]:
    """Names of DirectShow audio capture devices (Windows)."""
    if not sysinfo.IS_WINDOWS or not ffmpeg_path():
        return []
    result = _run_quiet(["ffmpeg", "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"])
    if result is None:
        return []
    devices: list[str] = []
    for line in (result.stderr or "").splitlines():
        match = re.search(r'"([^"]+)"\s+\(audio\)', line)
        if match and not match.group(1).startswith("@device"):
            devices.append(match.group(1))
    return devices


def parse_avfoundation_audio_devices(listing: str) -> list[str]:
    """Audio device names out of `ffmpeg -f avfoundation -list_devices true`."""
    _, _, audio = listing.partition("AVFoundation audio devices:")
    return [match.strip() for match in re.findall(r"\] \[\d+\] (.+?)(?:\s+\[uid:[^\]]*\])?\s*$", audio, re.MULTILINE)]


def list_avfoundation_audio_devices() -> list[str]:
    """Names of the audio inputs macOS offers, loopback devices included."""
    result = _run_quiet(["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""])
    return parse_avfoundation_audio_devices(result.stderr) if result else []


def pick_system_audio_device(devices: list[str]) -> str:
    for device in devices:
        if any(hint in device.lower() for hint in _LOOPBACK_HINTS):
            return device
    return ""


def _bitrate_kbps(quality: str) -> int:
    quality = str(quality).strip().lower()
    if quality.isdigit():
        return max(500, int(quality))
    return {"medium": 8000, "high": 14000, "very_high": 20000, "ultra": 32000}.get(quality, 20000)


def choose_video_encoder(prefer: str = "auto", codec: str = "h264") -> str:
    """Probe the requested hardware codec once, falling back through H.264 to software."""
    if prefer != "auto":
        return prefer
    codec = "hevc" if codec.lower() in ("hevc", "h265") else "h264"
    if codec in _encoder_cache:
        return _encoder_cache[codec]
    for backend in ("videotoolbox",) if sysinfo.IS_MACOS else ("nvenc", "amf", "qsv"):
        name = f"{codec}_{backend}"
        probe = _run_quiet(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=size=256x256:rate=30:duration=0.3",
             "-c:v", name, "-f", "null", "-"],
            timeout=20.0,
        )
        if probe is not None and probe.returncode == 0:
            _encoder_cache[codec] = name
            return name
    fallback = choose_video_encoder() if codec == "hevc" else "libx264"
    _encoder_cache[codec] = fallback
    return fallback


def _encoder_args(
    encoder: str, kbps: int, fps: int, *, bitrate_mode: str = "cbr", eco_mode: str = "auto"
) -> list[str]:
    variable = eco_mode == "eco" or bitrate_mode in ("auto", "vbr", "qp")
    limits = ["-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-g", str(fps * SEGMENT_SECONDS)]
    # AMF, QSV and VideoToolbox need a target below the peak for variable bitrate.
    rate = ["-b:v", f"{kbps // 2 if variable else kbps}k", *limits]
    video = ["-c:v", encoder]
    if encoder.endswith("_nvenc"):
        if variable:
            return [*video, "-preset", "p2", "-tune", "ull", "-rc", "vbr", "-cq", "25", "-b:v", "0", *limits]
        return [*video, "-preset", "p4", "-tune", "ll", "-rc", "cbr", *rate]
    if encoder.endswith("_amf"):
        mode = ["-quality", "speed", "-rc", "vbr_peak"] if variable else ["-rc", "cbr"]
        return [*video, "-usage", "lowlatency", *mode, *rate]
    if encoder.endswith("_qsv"):
        return [*video, "-preset", "veryfast", *rate]
    if encoder.endswith("_videotoolbox"):
        profile = "main" if encoder.startswith("hevc") else "high"
        return [*video, "-realtime", "1", "-profile:v", profile, *rate]
    software = ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency"]
    return [*software, "-crf", "25", *limits] if variable else [*software, *rate]


def capture_methods(cfg: dict[str, Any]) -> list[str]:
    """Screen-capture back-ends to try, best first."""
    rec = cfg.get("recorder", {})
    if str(rec.get("ffmpeg_input", "")).strip():
        return ["custom"]
    if sysinfo.IS_WINDOWS:
        wanted = str(rec.get("capture_method", "auto"))
        order = ["ddagrab", "gdigrab"] if wanted in ("auto", "ddagrab") else ["gdigrab"]
        return [m for m in order if m != "ddagrab" or ffmpeg_has_filter("ddagrab")] or ["gdigrab"]
    if sysinfo.IS_MACOS:
        use_helper = str(rec.get("capture_method", "auto")) != "avfoundation" and macos.helper_path()
        return ["screencapturekit", "avfoundation"] if use_helper else ["avfoundation"]
    if sysinfo.IS_LINUX and os.environ.get("WAYLAND_DISPLAY"):
        own = linux_capture.methods(cfg)
        if qt_capture.can_capture_wayland():
            return [*own, "qt_wayland"]  # x11grab would record black, because it sees no Wayland window
        if own:
            return own
    return ["x11grab"]


def _video_input(method: str, cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(input args, extra video-filter chain) for a capture method."""
    rec = cfg.get("recorder", {})
    fps = recorded_fps(rec)
    cursor = 1 if rec.get("capture_cursor", True) else 0
    if method == "custom":
        words = shlex.split(str(rec.get("ffmpeg_input")), posix=not sysinfo.IS_WINDOWS)
        # The Windows rules keep backslashes, but also the quotes around a path with spaces.
        return [word[1:-1] if len(word) > 1 and word[0] == word[-1] and word[0] in "\"'" else word for word in words], []
    if method == "qt_wayland":
        return qt_capture.ffmpeg_input_args(cfg), [f"fps={fps}"]
    if method == "ddagrab":
        return ["-f", "lavfi", "-i", f"ddagrab=output_idx=0:framerate={fps}:draw_mouse={cursor}"], ["hwdownload", "format=bgra"]
    if method == "gdigrab":
        return ["-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", str(cursor), "-i", "desktop"], []
    if method == "avfoundation":
        screen = f"Capture screen {macos.display_number(rec.get('capture_target')) - 1}:none"
        capture = ["-capture_cursor", str(cursor), "-framerate", str(fps), "-pixel_format", "nv12"]
        width, height = _mac_max_size(rec)
        fit = f"scale=w='min(iw,{width})':h='min(ih,{height})':force_original_aspect_ratio=decrease:force_divisible_by=2"
        # AVFoundation delivers BT.709 colours without saying so, and players would guess wrong.
        # It may also send pictures much faster than asked, which would leave the clip's clock running ahead.
        return ["-f", "avfoundation", *capture, "-i", screen], [f"fps={fps}", fit, _BT709]
    display = os.environ.get("DISPLAY", ":0")
    return ["-f", "x11grab", "-framerate", str(fps), "-draw_mouse", str(cursor), "-i", display], []


def capture_size(rec: dict[str, Any]) -> tuple[int, int]:
    """Configured width and height, or zeroes for native resolution."""
    match = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", str(rec.get("resolution", "")))
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def _mac_max_size(rec: dict[str, Any]) -> tuple[int, int]:
    """The box the picture has to fit. Hardware H.264 stops at 4096 x 2304, which only 5K and 6K displays exceed."""
    width, height = capture_size(rec)
    return min(width or 4096, 4096), min(height or 2304, 2304)


def sound_inputs(cfg: dict[str, Any], method: str) -> list[tuple[str, list[str]]]:
    """(track, input for ffmpeg) of every sound next to the picture, system audio first. Some captures bring their own."""
    if method in ("custom", "screencapturekit", *linux_capture.METHODS):
        return []
    rec = cfg.get("recorder", {})
    tracks = [str(t) for t in rec.get("audio_tracks", [])]
    found: list[tuple[str, list[str]]] = []
    if sysinfo.IS_LINUX:
        if "default_output" in tracks:
            found.append(("default_output", ["-f", "pulse", "-i", "@DEFAULT_MONITOR@"]))
        if "default_input" in tracks:
            found.append(("default_input", ["-f", "pulse", "-i", "default"]))
        return found
    windows = sysinfo.IS_WINDOWS
    prefix = "windows" if windows else "mac"

    def source(device: str) -> list[str]:
        return ["-f", "dshow", "-i", f"audio={device}"] if windows else ["-f", "avfoundation", "-i", f":{device}"]

    if "default_output" in tracks:
        system = str(rec.get(f"{prefix}_system_audio", "auto"))
        if system == "auto":
            system = pick_system_audio_device(list_dshow_audio_devices() if windows else list_avfoundation_audio_devices())
            if windows and not system:
                from . import win_audio

                if win_audio.helper_path():
                    found.append(("default_output", win_audio.loopback_input_args()))
        if system and system != "none":
            found.append(("default_output", source(system)))
    mic = str(rec.get(f"{prefix}_mic_device", "")).strip()
    if "default_input" in tracks and mic:
        found.append(("default_input", source(mic)))
    return found


def build_helper_command(cfg: dict[str, Any]) -> list[str]:
    """The ScreenCaptureKit helper, which sends picture and sound to ffmpeg as one live Matroska stream."""
    rec = cfg.get("recorder", {})
    tracks = [str(t) for t in rec.get("audio_tracks", [])]
    width, height = _mac_max_size(rec)
    cmd = [
        macos.helper_path() or macos.HELPER, "capture",
        "--display", str(macos.display_number(rec.get("capture_target"))),
        "--fps", str(recorded_fps(rec)),
        "--max-size", f"{width}x{height}",
        "--bitrate", str(_bitrate_kbps(str(rec.get("quality", "20000")))),
    ]  # fmt: skip
    if not rec.get("capture_cursor", True):
        cmd.append("--no-cursor")
    if "default_output" in tracks and str(rec.get("mac_system_audio", "auto")) != "none":
        cmd.append("--system-audio")
    if "default_input" in tracks:
        cmd += ["--microphone", str(rec.get("mac_mic_device", "")).strip() or "default"]
    return cmd


def build_ffmpeg_buffer_command(
    cfg: dict[str, Any], buffer_dir: Path, method: str, encoder: str | None = None, *, ring_seconds: int = 0,
    sounds: list[tuple[str, list[str]]] | None = None,
) -> list[str]:
    """ffmpeg command that records into a wrap-around ring of 2-second MPEG-TS segments."""
    rec = cfg.get("recorder", {})
    fps = recorded_fps(rec)
    audio_codec = ["-c:a", "aac", "-b:a", f"{int(rec.get('audio_bitrate_kbps', 160))}k"]

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y"]
    if method == "screencapturekit" or (method in linux_capture.METHODS and linux_capture.encodes()):
        # The helper has already encoded the picture and put a keyframe at the start of every segment.
        cmd += ["-f", "matroska", "-i", "pipe:0", "-map", "0:v:0", "-map", "0:a?", "-c:v", "copy", *audio_codec]
        cmd += ["-af", "aresample=async=1000"]
    else:
        own = method in linux_capture.METHODS  # comes as plain pixels of the right size, with its sound
        video_args, filters = (["-f", "matroska", "-i", "pipe:0"], [_BT709]) if own else _video_input(method, cfg)
        resolution = str(rec.get("resolution", "0x0"))
        if resolution and resolution != "0x0" and "x" in resolution and not own and method not in ("avfoundation", "qt_wayland"):
            filters = [*filters, "scale=" + resolution.replace("x", ":", 1)]
        filters = [*filters, "format=yuv420p"]
        sounds = sound_inputs(cfg, method) if sounds is None else sounds
        eco_mode = str(rec.get("gpu_eco_mode", "auto"))
        codec = str(rec.get("codec", "h264"))
        if codec == "auto":
            codec = "h264"
        encoder = encoder or choose_video_encoder(str(rec.get("ffmpeg_encoder", "auto")), codec)
        cmd += [*video_args, *(word for _track, source in sounds for word in source), "-map", "0:v:0"]
        for index in range(len(sounds)):
            cmd += ["-map", f"{index + 1}:a:0"]
        if own:
            cmd += ["-map", "0:a?", "-fps_mode", "vfr"]  # a still screen stays cheap
        cmd += ["-vf", ",".join(filters)]
        cmd += _encoder_args(
            encoder, _bitrate_kbps(str(rec.get("quality", "20000"))), fps,
            bitrate_mode=str(rec.get("bitrate_mode", "cbr")), eco_mode=eco_mode,
        )
        cmd += ["-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})"]
        if sounds or own:
            cmd += audio_codec
        if own or sounds and method in ("avfoundation", "qt_wayland"):
            cmd += ["-af", "aresample=async=1000"]
    wrap = math.ceil(max(ring_seconds, clip_seconds(cfg)) / SEGMENT_SECONDS) + 3
    cmd += [
        "-f", "segment",
        "-segment_time", str(SEGMENT_SECONDS),
        "-segment_wrap", str(wrap),
        "-segment_format", "mpegts",
        # Write everything at once. ffmpeg would hold back 256 KB, which is the last two seconds of a quiet scene.
        "-segment_format_options", "flush_packets=1",
        "-reset_timestamps", "0",
        str(buffer_dir / "seg_%03d.ts"),
    ]
    return cmd


def build_capture_commands(
    cfg: dict[str, Any], buffer_dir: Path, method: str, *, ring_seconds: int = 0,
    sounds: list[tuple[str, list[str]]] | None = None,
) -> list[list[str]]:
    """The programs that make up one capture, each feeding the next."""
    sounds = sound_inputs(cfg, method) if sounds is None else sounds
    ffmpeg = build_ffmpeg_buffer_command(cfg, buffer_dir, method, ring_seconds=ring_seconds, sounds=sounds)
    if method == "screencapturekit":
        return [build_helper_command(cfg), ffmpeg]
    if method in linux_capture.METHODS:
        return [linux_capture.build_command(cfg, method), ffmpeg]
    if method == "qt_wayland":
        return [qt_capture.build_capture_command(cfg), ffmpeg]
    if any(source[-1] == "pipe:0" for _track, source in sounds):
        from . import win_audio

        return [win_audio.build_loopback_command(), ffmpeg]
    return [ffmpeg]


# --------------------------------------------------------------------------------------------------
# The buffer
# --------------------------------------------------------------------------------------------------


def _log_path() -> Path:
    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "recorder.log"


class _Capture:
    """One running capture: ffmpeg alone, or a helper feeding it picture or sound through a pipe."""

    def __init__(self, commands: list[list[str]], log: Any, *, helper_sends_all: bool = True) -> None:
        self._helper_sends_all = helper_sends_all  # or else ffmpeg has other inputs, which go on without the helper
        self._helper: subprocess.Popen[bytes] | None = None
        feed: Any = subprocess.PIPE
        if len(commands) > 1:
            self._helper = subprocess.Popen(
                commands[0], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, **sysinfo.no_window_kwargs()
            )
            feed = self._helper.stdout
        try:
            self._ffmpeg = subprocess.Popen(commands[-1], stdin=feed, stdout=log, stderr=log, **sysinfo.no_window_kwargs())
        except OSError:
            if self._helper is not None:
                _force_end(self._helper)
            raise
        if self._helper is not None and self._helper.stdout is not None:
            self._helper.stdout.close()  # ffmpeg alone reads it, so the helper notices when ffmpeg goes away
        self.pid = self._ffmpeg.pid

    def poll(self) -> int | None:
        """None while everything runs, else the exit code of the program that ended first."""
        if self._helper is not None and self._helper.poll() is not None:
            return self._helper.returncode
        return self._ffmpeg.poll()

    def stop(self) -> None:
        """Finish cleanly, so that the last file is complete, then use force if that takes too long."""
        if self._helper is None:
            _stop_ffmpeg(self._ffmpeg)
            return
        # The helper ends when its input closes. ffmpeg then reads what is left in the pipe and closes the file.
        if self._helper.stdin is not None:
            try:
                self._helper.stdin.close()
            except OSError:
                pass
        try:
            self._helper.wait(timeout=6.0)
        except subprocess.TimeoutExpired:
            _force_end(self._helper)
        if not self._helper_sends_all and self._ffmpeg.poll() is None:
            if sysinfo.IS_WINDOWS:
                _force_end(self._ffmpeg)  # has no gentler way without a console; the pieces are complete as they are
                return
            self._ffmpeg.send_signal(signal.SIGINT)
        try:
            self._ffmpeg.wait(timeout=6.0)
        except subprocess.TimeoutExpired:
            _force_end(self._ffmpeg)


class SharingRefused(RuntimeError):
    """The desktop did not let Clipz see the screen. Trying again would only ask the user again."""


class FFmpegReplayBuffer:
    """Drop-in counterpart of recorder.ReplayDaemon built on ffmpeg."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.staging_dir = expand_path(str(cfg.get("general", {}).get("staging_dir", "")))
        self.buffer_dir = self.staging_dir / _BUFFER_NAME
        self.proc: _Capture | None = None
        self.method = ""
        self.warning = ""  # something the user should know although recording works
        self.stopped_by_user = False  # macOS and Wayland let the user end or refuse any screen recording
        self.sounds: list[str] = []  # the audio tracks that are really recorded
        self._capture_cfg = cfg
        self._microphone_check_at: float | None = None  # when to look again whether macOS allows the microphone
        self._hold = clip_seconds(cfg)
        self._ring_lock = threading.Lock()
        self._ring_done = threading.Event()
        self._ring_keeper: threading.Thread | None = None
        self._recording: Path | None = None
        self._recorded_until = 0  # when the last piece that is in the recording was finished (st_mtime_ns)
        self._recording_over = False

    # ------------------------------------------------------------------ lifecycle

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def waiting(self) -> bool:
        """On Wayland the capture runs before the user has chosen a screen. Until then there is no picture."""
        return self.method in _ASKS and self.is_running() and not self._segments()

    def _clear_segments(self) -> None:
        if self.buffer_dir.is_dir():
            for stale in self.buffer_dir.glob("seg_*.ts"):
                stale.unlink(missing_ok=True)

    def _ring_folder(self) -> Path:
        """Where the ring lives: in memory if the user wants that and there is plenty, else on the disk."""
        rec = self.cfg.get("recorder", {})
        memory = runtime_dir()
        if sysinfo.IS_LINUX and os.environ.get("XDG_RUNTIME_DIR") and str(rec.get("replay_storage", "ram")) == "ram":
            seconds = longest_buffer(self.cfg) + 3 * SEGMENT_SECONDS
            needed = seconds * (_bitrate_kbps(str(rec.get("quality", "20000"))) + 500) * 125
            try:
                memory.mkdir(parents=True, exist_ok=True, mode=0o700)
                if shutil.disk_usage(memory).free > 2 * needed:
                    return memory / _BUFFER_NAME
            except OSError:
                pass
        return self.staging_dir / _BUFFER_NAME

    def start(self) -> int:
        if self.is_running() and self.proc:
            return self.proc.pid
        if not ffmpeg_path():
            raise RuntimeError(f"ffmpeg was not found. {sysinfo.ffmpeg_install_hint()}")
        methods = capture_methods(self.cfg)
        self.warning, self.stopped_by_user, self._capture_cfg = "", False, self.cfg
        if sysinfo.IS_MACOS and methods != ["custom"]:
            macos.require_screen_access()
            self._capture_cfg = self._with_allowed_microphone()
        self._clear_segments()
        self.buffer_dir = self._ring_folder()
        self.buffer_dir.mkdir(parents=True, exist_ok=True)
        self._clear_segments()
        errors: list[str] = []
        attempts: list[tuple[str, list[tuple[str, list[str]]]]] = []
        for method in methods:
            sounds = sound_inputs(self._capture_cfg, method)
            attempts += [(method, sounds), (method, [])] if sounds else [(method, [])]  # silent clips beat no clips
        silent_because = ""
        for method, sounds in attempts:
            if method == "screencapturekit":
                self.sounds = [str(track) for track in self._capture_cfg.get("recorder", {}).get("audio_tracks", [])]
            elif method in linux_capture.METHODS:
                self.sounds = linux_capture.sounds(self._capture_cfg)
            else:
                self.sounds = [track for track, _source in sounds]
            capture = self._launch(method, sounds)
            deadline = time.monotonic() + 2.5
            while (code := capture.poll()) is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if code is None:
                self.proc, self.method = capture, method
                if silent_because == method:
                    self.warning = "The sound could not be recorded, so clips are silent. Check the sound devices in Settings."
                self._ring_done.clear()
                self._ring_keeper = threading.Thread(target=self._keep_ring, name="clipz-ring", daemon=True)
                self._ring_keeper.start()
                return capture.pid
            capture.stop()
            if method == "screencapturekit" and code == macos.HELPER_NO_PERMISSION:
                raise macos.PermissionNeeded(macos.permission_help("screen"))
            if method in _ASKS and code == _NO_SCREEN:
                raise SharingRefused(_SHARE_A_SCREEN)
            if method == linux_capture.KDE and code == linux_capture.NOT_CONNECTED:
                # The other ways would ask which screen to share, or record a different one.
                target = self.cfg.get("recorder", {}).get("capture_target")
                raise RuntimeError(f"The screen {target} is not connected. Choose another one under Settings, Recording.")
            silent_because = method if sounds else ""
            errors.append(f"{method}: exited with code {code}")
        tail = _tail_of_log()
        raise RuntimeError("ffmpeg could not start capturing (" + "; ".join(errors) + ")" + (f":\n{tail}" if tail else ""))

    def _launch(self, method: str, sounds: list[tuple[str, list[str]]]) -> _Capture:
        commands = build_capture_commands(
            self._capture_cfg, self.buffer_dir, method, ring_seconds=longest_buffer(self.cfg), sounds=sounds
        )
        log_file = _log_path()
        if log_file.is_file() and log_file.stat().st_size > 512 * 1024:
            log_file.write_text("", encoding="utf-8")
        with log_file.open("ab") as log:
            line = " | ".join(" ".join(command) for command in commands)
            log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting ({method}): {line}\n".encode())
            log.flush()
            return _Capture(commands, log, helper_sends_all=method == "screencapturekit" or not sounds)

    def _with_allowed_microphone(self) -> dict[str, Any]:
        """The settings to record with. Without permission for the microphone everything else is recorded all the same."""
        recorder = self.cfg.get("recorder", {})
        tracks = [str(track) for track in recorder.get("audio_tracks", [])]
        self._microphone_check_at = None
        if "default_input" not in tracks:
            return self.cfg
        state = macos.microphone_state()
        if state == "allowed":
            return self.cfg
        if state == "undecided":
            macos.ask_for_microphone()
        self.warning = macos.permission_help("microphone")
        self._microphone_check_at = time.monotonic() + (5.0 if state == "undecided" else 60.0)
        return {**self.cfg, "recorder": {**recorder, "audio_tracks": [t for t in tracks if t != "default_input"]}}

    def restart_reason(self) -> str:
        """Why the running capture should be started afresh, or ""."""
        if self._microphone_check_at is None or time.monotonic() < self._microphone_check_at or self.is_recording():
            return ""
        state = macos.microphone_state()
        self._microphone_check_at = time.monotonic() + (5.0 if state == "undecided" else 60.0)
        return "the microphone is allowed now" if state == "allowed" else ""

    def stop_reason(self) -> str:
        """What to tell the user after the capture ended on its own."""
        code = self.proc.poll() if self.proc else None
        if self.method in _ASKS and code == _NO_SCREEN:
            return _SHARE_A_SCREEN
        if self.method == "screencapturekit":
            if code == macos.HELPER_NO_PERMISSION:
                return macos.permission_help("screen")
            if code == macos.HELPER_STOPPED_BY_USER:
                return "You stopped the recording from the macOS menu bar. Start the recorder in Clipz to go on."
            said = [line for line in _tail_of_log(50).splitlines() if line.startswith(f"{macos.HELPER}: ")]
            if code and said:
                return said[-1].partition(": ")[2]
        return _tail_of_log() or "The recorder stopped unexpectedly."

    def stop(self) -> None:
        if self.proc is not None:
            ended_by_hand = {"screencapturekit": macos.HELPER_STOPPED_BY_USER, **dict.fromkeys(_ASKS, _NO_SCREEN)}
            self.stopped_by_user = self.method in ended_by_hand and self.proc.poll() == ended_by_hand[self.method]
            self.proc.stop()
        self.proc = None
        self._ring_done.set()
        if self._ring_keeper is not None:
            self._ring_keeper.join()
            self._ring_keeper = None
        with self._ring_lock:
            self._end_recording()
        if self.buffer_dir.parent == runtime_dir():
            self._clear_segments()  # gives the memory back

    # ------------------------------------------------------------------ the ring

    def hold(self, seconds: int) -> None:
        """Keep at least this much from now on. Never less than a clip is long, never more than the ring has room for."""
        self._hold = min(max(clip_seconds(self.cfg), seconds), longest_buffer(self.cfg))

    def _segments(self) -> list[Path]:
        """The pieces in the ring, oldest first. The last one is still being written while the capture runs."""
        found: list[tuple[int, Path]] = []
        for path in self.buffer_dir.glob("seg_*.ts"):
            try:
                stat = path.stat()
            except OSError:
                continue  # it has just been dropped
            if stat.st_size > 0:
                found.append((stat.st_mtime_ns, path))
        return [path for _written, path in sorted(found)]

    def _keep_ring(self) -> None:
        while not self._ring_done.wait(0.5):
            with self._ring_lock:
                pieces = self._segments()
                self._collect(pieces[:-1])
                too_old = time.time() - self._hold - 2 * SEGMENT_SECONDS
                for piece in pieces[:-1]:
                    try:
                        if piece.stat().st_mtime < too_old:
                            piece.unlink()
                    except OSError:
                        pass  # Windows does not delete what somebody is reading; it goes next time

    # ------------------------------------------------------------------ saving

    def save(self, seconds: float | None = None) -> Path:
        """The last `seconds`, or as much as the user wants a clip to be, as an MP4 in the staging folder."""
        count = math.ceil(float(seconds or clip_seconds(self.cfg)) / SEGMENT_SECONDS) + 1
        return self._save(lambda pieces: pieces[-count:])[0]

    def save_stretch(self, start: float, end: float) -> tuple[Path, float]:
        """An MP4 that covers `start` to `end` (epoch seconds) as far as the ring reaches, and when it really ends."""

        def covering(pieces: list[Path]) -> list[Path]:
            finished = [piece.stat().st_mtime for piece in pieces[:-1]]
            if finished and end < finished[0] - SEGMENT_SECONDS:
                raise RuntimeError("The replay buffer no longer has that moment.")
            first = sum(1 for at in finished if at <= start)
            last = sum(1 for at in finished if at < end)
            return pieces[first : max(first, last) + 1]

        return self._save(covering)

    def _save(self, choose: Callable[[list[Path]], list[Path]]) -> tuple[Path, float]:
        if not self.is_running():
            raise RuntimeError("The replay buffer is not running.")
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        out = self.staging_dir / f"Replay_{stamp}_{secrets.token_hex(6)}.mp4"
        joined = out.with_name(f".{out.stem}.{threading.get_ident()}.ts")
        try:
            with self._ring_lock:  # nothing may be dropped meanwhile
                pieces = self._segments()
                if not pieces:
                    raise RuntimeError("Nothing has been buffered yet. Wait a few seconds and try again.")
                chosen = choose(pieces)
                ended_at = time.time() if chosen[-1] == pieces[-1] else chosen[-1].stat().st_mtime
                for piece in chosen:
                    _append(joined, piece)
            result = _to_mp4(joined, out, timeout=120.0)
        finally:
            joined.unlink(missing_ok=True)
        if result:
            raise RuntimeError(f"Saving the clip failed: {result}")
        return out, ended_at

    # ------------------------------------------------------------------ continuous recording
    #
    # A recording is put together from the pieces of the ring as they are finished. A capture of its own would cost the
    # game as much again, Windows often opens a sound device only once, and macOS ends every capture of a program when
    # one of them stops. The file is a transport stream, which stays playable whatever happens: an MP4 is worthless
    # until its index has been written, and that takes a while after a long recording.

    def toggle_recording(self) -> Path | None:
        """Start continuous recording (returns None) or stop it (returns the finished file)."""
        if self.is_recording():
            return self.stop_recording()
        if not self.is_running():
            raise RuntimeError("The replay buffer is not running.")
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        with self._ring_lock:
            finished = self._segments()[:-1]
            self._recorded_until = finished[-1].stat().st_mtime_ns if finished else 0
            self._recording = self.staging_dir / f"Recording_{time.strftime('%Y-%m-%d_%H-%M-%S')}_{secrets.token_hex(6)}.ts"
            self._recording_over = False
        return None

    def _collect(self, pieces: list[Path]) -> None:
        """Add those `pieces` to the recording that are not in it yet. Call it with the ring locked."""
        if self._recording is None or self._recording_over:
            return
        try:
            for piece in pieces:
                written = piece.stat().st_mtime_ns
                if written > self._recorded_until:
                    _append(self._recording, piece)
                    self._recorded_until = written
        except OSError as exc:
            self._recording_over = True
            print(f"[clipz] The recording cannot go on: {exc}", file=sys.stderr, flush=True)

    def _end_recording(self) -> None:
        self._collect(self._segments())
        self._recording_over = True

    def stop_recording(self) -> Path | None:
        with self._ring_lock:
            self._end_recording()
            path, self._recording = self._recording, None
        return path if path and path.is_file() else None

    def is_recording(self) -> bool:
        return self._recording is not None and not self._recording_over and self.is_running()

    def ended_recording(self) -> Path | None:
        """The file of a recording that ended on its own, for example because the disk is full."""
        return None if self.is_recording() else self.stop_recording()

    def leftover_recordings(self) -> list[Path]:
        """Recordings that an earlier run could not finish, because of a crash or a power cut."""
        for partial in (*self.staging_dir.glob(".Recording_*.part.mp4"), *self.staging_dir.glob(".Replay_*.ts")):
            partial.unlink(missing_ok=True)
        files = [p for p in self.staging_dir.glob("Recording_*.*") if p.suffix in (".ts", ".mp4")]
        return sorted(p for p in files if probe_media(p).duration_sec > 0)


_PACKET = 188  # bytes in a transport stream packet


def _append(target: Path, piece: Path) -> None:
    """Add a piece of the ring to `target`. Their clocks go on from one to the next, so that is all it takes."""
    with piece.open("rb") as source, target.open("ab") as sink:
        while chunk := source.read(_PACKET * 8192):
            sink.write(chunk[: len(chunk) - len(chunk) % _PACKET])


def _to_mp4(stream: Path, out: Path, timeout: float) -> str:
    """Put a transport stream into an MP4 as it is. Returns what went wrong, or ""."""
    result = _run_quiet(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "mpegts", "-i", str(stream),
         "-map", "0", "-c", "copy", "-movflags", "+faststart", str(out)],
        timeout=timeout,
    )  # fmt: skip
    if result is not None and result.returncode == 0 and out.is_file():
        return ""
    out.unlink(missing_ok=True)
    if result is None:
        return "ffmpeg could not run"
    return result.stderr.strip()[-300:] or "ffmpeg did not produce an MP4"


def finish_recording(path: Path) -> Path:
    """Turn the transport stream of a continuous recording into an MP4. If that fails the stream is kept as it is."""
    if path.suffix != ".ts":
        return path
    partial = path.with_name(f".{path.stem}.{os.getpid()}.part.mp4")
    if _to_mp4(path, partial, timeout=4 * 3600.0):
        print(f"[clipz] {path.name} could not become an MP4 and stays as it is", file=sys.stderr, flush=True)
        return path
    final = path.with_suffix(".mp4")
    partial.replace(final)
    path.unlink(missing_ok=True)
    return final


def _stop_ffmpeg(proc: subprocess.Popen[bytes]) -> None:
    """Ask ffmpeg to finish cleanly ('q' on stdin), then force it if it does not."""
    try:
        if proc.stdin:
            proc.stdin.write(b"q\n")
            proc.stdin.close()
    except OSError:
        pass  # it has ended already
    try:
        proc.wait(timeout=6.0)
    except subprocess.TimeoutExpired:
        _force_end(proc)


def _force_end(proc: subprocess.Popen[bytes]) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3.0)


def _tail_of_log(max_lines: int = 6) -> str:
    try:
        lines = _log_path().read_text(encoding="utf-8", errors="ignore").strip().splitlines()
    except OSError:
        return ""
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith("--- "):
            lines = lines[index + 1 :]
            break
    return "\n".join(lines[-max_lines:])


def take_ffmpeg_screenshot(out: Path) -> None:
    """One screenshot through ffmpeg (gdigrab on Windows, x11grab on X11)."""
    method = "gdigrab" if sysinfo.IS_WINDOWS else "x11grab"
    video, _filters = _video_input(method, {"recorder": {"fps": 1, "capture_cursor": True}})
    result = _run_quiet(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *video, "-frames:v", "1", str(out)], timeout=20.0)
    if result is None or result.returncode != 0 or not out.is_file():
        raise RuntimeError("ffmpeg could not capture a screenshot" + (f": {result.stderr.strip()[-200:]}" if result else ""))


# --------------------------------------------------------------------------------------------------
# Loopback control channel (daemon <-> CLI / desktop app / auto-clip engine)
# --------------------------------------------------------------------------------------------------


def control_file() -> Path:
    directory = runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "control.json"


class ControlServer:
    """JSON-lines server on 127.0.0.1 guarded by a random token kept in the user's private runtime folder."""

    def __init__(self, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self._handler = handler
        self._token = secrets.token_hex(16)
        outer = self

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                try:
                    request = json.loads(self.rfile.readline(65536).decode("utf-8", errors="ignore"))
                    if not isinstance(request, dict) or not secrets.compare_digest(
                        str(request.get("token", "")), outer._token
                    ):
                        reply: dict[str, Any] = {"ok": False, "error": "unauthorized"}
                    else:
                        reply = outer._handler(request)
                except Exception as exc:  # noqa: BLE001 (never let a bad request kill the daemon)
                    reply = {"ok": False, "error": str(exc)}
                self.wfile.write((json.dumps(reply) + "\n").encode("utf-8"))

        class _Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="clipz-control")

    def start(self) -> None:
        self._thread.start()
        path = control_file()
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps({"port": self.port, "token": self._token, "pid": os.getpid()}), encoding="utf-8")
        temporary.replace(path)

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        control_file().unlink(missing_ok=True)


def send_control(command: dict[str, Any], timeout: float = 30.0) -> dict[str, Any] | None:
    """Send one command to the running daemon. None if there is no daemon to talk to."""
    try:
        info = json.loads(control_file().read_text(encoding="utf-8"))
        port, token = int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as conn:
            conn.settimeout(timeout)
            conn.sendall((json.dumps({**command, "token": token}) + "\n").encode("utf-8"))
            reply = conn.makefile("rb").readline()
    except OSError:
        return None
    try:
        data = json.loads(reply.decode("utf-8", errors="ignore"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def control_available() -> bool:
    reply = send_control({"cmd": "ping"}, timeout=3.0)
    return bool(reply and reply.get("ok"))
