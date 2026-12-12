"""Replay buffer built on ffmpeg: a rolling ring of short segments that is stitched into a clip on demand.

This is what makes Clipz work on Windows (screen capture through ddagrab/gdigrab, audio through DirectShow) and
on Linux/X11 systems without gpu-screen-recorder. Linux with gpu-screen-recorder keeps using that faster,
zero-copy path (see recorder.py).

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
import socket
import socketserver
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import sysinfo
from .config import cache_dir, expand_path, runtime_dir

SEGMENT_SECONDS = 2
_BUFFER_NAME = "buffer"
_encoder_cache: dict[str, str] = {}

# DirectShow devices that capture what you hear (system audio) on Windows.
_LOOPBACK_HINTS = ("stereo mix", "virtual-audio-capturer", "what u hear", "wave out mix", "loopback", "cable output", "vb-audio")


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


def choose_video_encoder(prefer: str = "auto") -> str:
    """The best H.264 encoder that really works here: NVENC, AMF, QSV, else software x264."""
    if prefer != "auto":
        return prefer
    if "h264" in _encoder_cache:
        return _encoder_cache["h264"]
    chosen = "libx264"
    for name in ("h264_nvenc", "h264_amf", "h264_qsv"):
        probe = _run_quiet(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=size=256x256:rate=30:duration=0.3",
             "-c:v", name, "-f", "null", "-"],
            timeout=20.0,
        )
        if probe is not None and probe.returncode == 0:
            chosen = name
            break
    _encoder_cache["h264"] = chosen
    return chosen


def _encoder_args(encoder: str, kbps: int, fps: int) -> list[str]:
    common = ["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-g", str(fps * SEGMENT_SECONDS)]
    if encoder == "h264_nvenc":
        return ["-c:v", encoder, "-preset", "p4", "-tune", "ll", "-rc", "cbr", *common]
    if encoder == "h264_amf":
        return ["-c:v", encoder, "-usage", "lowlatency", "-rc", "cbr", *common]
    if encoder == "h264_qsv":
        return ["-c:v", encoder, "-preset", "veryfast", *common]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", *common]


def capture_methods(cfg: dict[str, Any]) -> list[str]:
    """Screen-capture back-ends to try, best first."""
    rec = cfg.get("recorder", {})
    if str(rec.get("ffmpeg_input", "")).strip():
        return ["custom"]
    if sysinfo.IS_WINDOWS:
        wanted = str(rec.get("capture_method", "auto"))
        order = ["ddagrab", "gdigrab"] if wanted in ("auto", "ddagrab") else ["gdigrab"]
        return [m for m in order if m != "ddagrab" or ffmpeg_has_filter("ddagrab")] or ["gdigrab"]
    return ["x11grab"]


def _video_input(method: str, cfg: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(input args, extra video-filter chain) for a capture method."""
    rec = cfg.get("recorder", {})
    fps = int(rec.get("fps", 60))
    cursor = 1 if rec.get("capture_cursor", True) else 0
    if method == "custom":
        return shlex.split(str(rec.get("ffmpeg_input")), posix=not sysinfo.IS_WINDOWS), []
    if method == "ddagrab":
        return ["-f", "lavfi", "-i", f"ddagrab=output_idx=0:framerate={fps}:draw_mouse={cursor}"], ["hwdownload", "format=bgra"]
    if method == "gdigrab":
        return ["-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", str(cursor), "-i", "desktop"], []
    display = os.environ.get("DISPLAY", ":0")
    return ["-f", "x11grab", "-framerate", str(fps), "-draw_mouse", str(cursor), "-i", display], []


def _audio_inputs(cfg: dict[str, Any]) -> tuple[list[str], int]:
    """(ffmpeg input args for audio, number of audio inputs). Windows DirectShow only."""
    if not sysinfo.IS_WINDOWS:
        return [], 0
    rec = cfg.get("recorder", {})
    tracks = [str(t) for t in rec.get("audio_tracks", [])]
    devices: list[str] = []
    if "default_output" in tracks:
        system = str(rec.get("windows_system_audio", "auto"))
        if system == "auto":
            system = pick_system_audio_device(list_dshow_audio_devices())
        if system and system != "none":
            devices.append(system)
    if "default_input" in tracks:
        mic = str(rec.get("windows_mic_device", "")).strip()
        if mic:
            devices.append(mic)
    args: list[str] = []
    for device in devices:
        args += ["-thread_queue_size", "1024", "-f", "dshow", "-i", f"audio={device}"]
    return args, len(devices)


def build_ffmpeg_buffer_command(
    cfg: dict[str, Any],
    buffer_dir: Path,
    method: str,
    encoder: str | None = None,
    *,
    recording_path: Path | None = None,
) -> list[str]:
    """ffmpeg command that records into a wrap-around ring of 2-second MPEG-TS segments (or one MP4 file)."""
    rec = cfg.get("recorder", {})
    fps = int(rec.get("fps", 60))
    replay = max(5, int(rec.get("replay_seconds", 60)))
    video_args, filters = _video_input(method, cfg)
    resolution = str(rec.get("resolution", "0x0"))
    if resolution and resolution != "0x0" and "x" in resolution:
        filters = [*filters, "scale=" + resolution.replace("x", ":", 1)]
    filters = [*filters, "format=yuv420p"]
    audio_args, audio_count = _audio_inputs(cfg)
    encoder = encoder or choose_video_encoder(str(rec.get("ffmpeg_encoder", "auto")))

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y", *video_args, *audio_args]
    cmd += ["-map", "0:v:0"]
    for index in range(audio_count):
        cmd += ["-map", f"{index + 1}:a:0"]
    cmd += ["-vf", ",".join(filters)]
    cmd += _encoder_args(encoder, _bitrate_kbps(str(rec.get("quality", "20000"))), fps)
    cmd += ["-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})"]
    if audio_count:
        cmd += ["-c:a", "aac", "-b:a", f"{int(rec.get('audio_bitrate_kbps', 160))}k"]
    if recording_path is not None:
        return [*cmd, "-movflags", "+faststart", str(recording_path)]
    wrap = math.ceil(replay / SEGMENT_SECONDS) + 3
    cmd += [
        "-f", "segment",
        "-segment_time", str(SEGMENT_SECONDS),
        "-segment_wrap", str(wrap),
        "-segment_format", "mpegts",
        "-reset_timestamps", "0",
        str(buffer_dir / "seg_%03d.ts"),
    ]
    return cmd


# --------------------------------------------------------------------------------------------------
# The buffer
# --------------------------------------------------------------------------------------------------


def _log_path() -> Path:
    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "recorder.log"


class FFmpegReplayBuffer:
    """Drop-in counterpart of recorder.ReplayDaemon built on ffmpeg."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.staging_dir = expand_path(str(cfg.get("general", {}).get("staging_dir", "")))
        self.buffer_dir = self.staging_dir / _BUFFER_NAME
        self.proc: subprocess.Popen[bytes] | None = None
        self._record_proc: subprocess.Popen[bytes] | None = None
        self._record_path: Path | None = None
        self.method = ""

    # ------------------------------------------------------------------ lifecycle

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _clear_segments(self) -> None:
        if self.buffer_dir.is_dir():
            for stale in self.buffer_dir.glob("seg_*.ts"):
                stale.unlink(missing_ok=True)

    def start(self) -> int:
        if self.is_running() and self.proc:
            return self.proc.pid
        if not ffmpeg_path():
            raise RuntimeError(
                "ffmpeg was not found. Install it (Windows: winget install Gyan.FFmpeg, Linux: your package manager)."
            )
        self.buffer_dir.mkdir(parents=True, exist_ok=True)
        self._clear_segments()
        errors: list[str] = []
        for method in capture_methods(self.cfg):
            cmd = build_ffmpeg_buffer_command(self.cfg, self.buffer_dir, method)
            log_file = _log_path()
            if log_file.is_file() and log_file.stat().st_size > 512 * 1024:
                log_file.write_text("", encoding="utf-8")
            with log_file.open("ab") as log:
                log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting ({method}): {' '.join(cmd)}\n".encode())
                log.flush()
                self.proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=log, stderr=log, **sysinfo.no_window_kwargs()
                )
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                code = self.proc.poll()
                if code is not None:
                    errors.append(f"{method}: exited with code {code}")
                    self.proc = None
                    break
                time.sleep(0.1)
            if self.proc is not None:
                self.method = method
                return self.proc.pid
        tail = _tail_of_log()
        raise RuntimeError("ffmpeg could not start capturing (" + "; ".join(errors) + ")" + (f":\n{tail}" if tail else ""))

    def stop(self) -> None:
        self.stop_recording()
        if self.proc is not None and self.proc.poll() is None:
            _stop_ffmpeg(self.proc)
        self.proc = None

    # ------------------------------------------------------------------ saving

    def _segments(self) -> list[Path]:
        files = [p for p in self.buffer_dir.glob("seg_*.ts") if p.is_file() and p.stat().st_size > 0]
        return sorted(files, key=lambda p: p.stat().st_mtime)

    def save(self, seconds: float | None = None) -> Path:
        """Stitch the most recent `seconds` (default: everything buffered) into an MP4 in the staging folder."""
        if not self.is_running():
            raise RuntimeError("The replay buffer is not running.")
        segments = self._segments()
        if not segments:
            raise RuntimeError("Nothing has been buffered yet. Wait a few seconds and try again.")
        if seconds:
            segments = segments[-(math.ceil(float(seconds) / SEGMENT_SECONDS) + 1):]
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        out = self.staging_dir / f"Replay_{stamp}_{int(time.time() * 1000) % 1000:03d}.mp4"
        listing = self.staging_dir / f".concat_{os.getpid()}_{threading.get_ident()}.txt"
        try:
            # Copy the files first: ffmpeg keeps overwriting the ring while we read it.
            snapshot: list[Path] = []
            for index, segment in enumerate(segments):
                copy = self.staging_dir / f".snap_{os.getpid()}_{threading.get_ident()}_{index:03d}.ts"
                shutil.copyfile(segment, copy)
                snapshot.append(copy)
            listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in snapshot), encoding="utf-8")
            result = _run_quiet(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                 "-map", "0", "-c", "copy", "-movflags", "+faststart", str(out)],
                timeout=120.0,
            )
        finally:
            listing.unlink(missing_ok=True)
            for leftover in self.staging_dir.glob(f".snap_{os.getpid()}_{threading.get_ident()}_*.ts"):
                leftover.unlink(missing_ok=True)
        if result is None or result.returncode != 0 or not out.is_file():
            out.unlink(missing_ok=True)
            detail = (result.stderr.strip()[-300:] if result else "ffmpeg could not run")
            raise RuntimeError(f"Saving the replay failed: {detail}")
        return out

    # ------------------------------------------------------------------ continuous recording

    def toggle_recording(self) -> Path | None:
        """Start continuous recording (returns None) or stop it (returns the finished file)."""
        if self._record_proc is not None and self._record_proc.poll() is None:
            return self.stop_recording()
        if not self.is_running():
            raise RuntimeError("The replay buffer is not running.")
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        out = self.staging_dir / f"Recording_{time.strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
        # Same capture settings, but a single growing MP4 instead of the segment ring.
        cmd = build_ffmpeg_buffer_command(
            self.cfg, self.buffer_dir, self.method or capture_methods(self.cfg)[0], recording_path=out
        )
        with _log_path().open("ab") as log:
            self._record_proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=log, stderr=log, **sysinfo.no_window_kwargs()
            )
        self._record_path = out
        return None

    def stop_recording(self) -> Path | None:
        proc, path = self._record_proc, self._record_path
        self._record_proc = self._record_path = None
        if proc is None:
            return None
        if proc.poll() is None:
            _stop_ffmpeg(proc)
        return path if path and path.is_file() and path.stat().st_size > 0 else None

    def is_recording(self) -> bool:
        return self._record_proc is not None and self._record_proc.poll() is None


def _stop_ffmpeg(proc: subprocess.Popen[bytes]) -> None:
    """Ask ffmpeg to finish cleanly ('q' on stdin), then force it if it does not."""
    try:
        if proc.stdin:
            proc.stdin.write(b"q\n")
            proc.stdin.flush()
            proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=6.0)
        return
    except subprocess.TimeoutExpired:
        pass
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
    """One screenshot through ffmpeg (Windows gdigrab / X11)."""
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
