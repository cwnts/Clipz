"""Replay buffer controller: the ffmpeg segment buffer (see ffbuffer.py), or gpu-screen-recorder on some Linux systems."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from . import linux_capture, macos, sysinfo
from .config import cache_dir, expand_path, recorded_fps, runtime_dir
from .db import ClipDatabase
from .detector import detect_active_context
from .games import canonical_game
from .moments import ClipRequest, clip_seconds, marks_between
from .namer import move_and_name_clip
from .tools import enforce_storage_quota, generate_thumbnail, notify, probe_media, trim_clip


def pid_file_path() -> Path:
    rdir = runtime_dir()
    rdir.mkdir(parents=True, exist_ok=True)
    return rdir / "recorder.pid"


def resolve_hook_script() -> Path | None:
    """Locate the clipz-hook executable passed to gpu-screen-recorder -sc."""
    # A packaged Clipz has its own, and so does a source folder. One on PATH may belong to another version, which does
    # not know what the clip was asked for.
    own = Path(__file__).resolve().parent.parent / "bin" / "clipz-hook"
    if sysinfo.is_frozen():
        bundled = sysinfo.install_dir() / "clipz-hook"
        if bundled.is_file():
            return bundled
    elif os.access(own, os.X_OK):
        return own
    which = shutil.which("clipz-hook")
    if which:
        return Path(which)
    for candidate in (Path("/usr/bin/clipz-hook"), Path.home() / ".local" / "bin" / "clipz-hook", own):
        if candidate.is_file():
            return candidate
    return None


def build_gsr_command(
    cfg: dict[str, Any], staging_dir: Path, hook_script: Path | None = None, *, hold: int = 0
) -> list[str]:
    """Construct verified gpu-screen-recorder CLI arguments from config. The buffer holds at least `hold` seconds."""
    rec = cfg.get("recorder", {})
    staging_dir.mkdir(parents=True, exist_ok=True)

    target = str(rec.get("capture_target", "screen"))
    fps = recorded_fps(rec)
    container = str(rec.get("container", "mp4"))
    codec = str(rec.get("codec", "h264"))
    eco_mode = str(rec.get("gpu_eco_mode", "auto"))
    eco = eco_mode == "eco"
    if codec == "auto":
        codec = "h264"  # HEVC keeps the encoder busier, and fewer programs play it
    bitrate_mode = str(rec.get("bitrate_mode", "cbr"))
    if bitrate_mode == "auto":
        bitrate_mode = "qp"
    quality = str(rec.get("quality", "20000"))
    if bitrate_mode in ("qp", "vbr") and quality not in ("medium", "high", "very_high", "ultra"):
        quality = "medium" if eco else "high"
    replay_sec = max(2, int(rec.get("replay_seconds", 60)), hold)
    replay_storage = str(rec.get("replay_storage", "ram"))
    restart_on_save = "yes" if rec.get("restart_replay_on_save", False) else "no"
    cursor = "yes" if rec.get("capture_cursor", True) else "no"
    audio_codec = str(rec.get("audio_codec", "aac"))
    audio_bitrate = int(rec.get("audio_bitrate_kbps", 160))

    cmd = [
        "gpu-screen-recorder",
        "-w",
        target,
        "-f",
        str(fps),
        "-c",
        container,
        "-k",
        codec,
        "-bm",
        bitrate_mode,
        "-q",
        quality,
        "-r",
        str(replay_sec),
        "-replay-storage",
        replay_storage,
        "-restart-replay-on-save",
        restart_on_save,
        "-cursor",
        cursor,
        "-ac",
        audio_codec,
        "-ab",
        str(audio_bitrate),
    ]

    resolution = str(rec.get("resolution", "0x0"))
    if resolution and resolution != "0x0":
        cmd.extend(["-s", resolution])

    if target == "portal" and rec.get("restore_portal_session", True):
        cmd.extend(["-restore-portal-session", "yes"])

    # A picture that did not change is not encoded again, which makes menus and the desktop almost free.
    cmd.extend(["-tune", "quality"] if eco_mode == "quality" else ["-fm", "content"])

    if eco or rec.get("low_power_amd", False):
        cmd.extend(["-low-power", "yes"])

    # Separate audio tracks (repeatable -a flag per gpu-screen-recorder(1))
    audio_tracks = rec.get("audio_tracks", ["default_output"])
    if isinstance(audio_tracks, list):
        for track in audio_tracks:
            track_str = str(track).strip()
            if track_str:
                cmd.extend(["-a", track_str])

    if hook_script:
        cmd.extend(["-sc", str(hook_script)])

    # Without a folder of their own, continuous recordings are silently refused while the replay buffer runs.
    cmd.extend(["-ro", str(staging_dir), "-o", str(staging_dir)])
    return cmd


# gpu-screen-recorder saves when it gets a signal, which cannot say anything, and then starts `clipz hook` with nothing
# but the file. So whoever asks for a clip leaves a note about it, and the hook picks up the one that fits.

_NOTES_LAST = 120.0


def _notes_folder() -> Path:
    folder = runtime_dir() / "saves"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _leave_note(request: ClipRequest) -> Path:
    note = _notes_folder() / f"{time.time_ns()}.json"
    unfinished = note.with_suffix(".tmp")
    unfinished.write_text(json.dumps(asdict(request)), encoding="utf-8")
    unfinished.replace(note)
    return note


def _notes() -> list[tuple[Path, ClipRequest]]:
    """The notes that nobody has picked up yet, the oldest first."""
    found: list[tuple[Path, ClipRequest]] = []
    for path in sorted(_notes_folder().glob("*.json")):
        try:
            request = ClipRequest.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (AttributeError, OSError, TypeError, ValueError):
            continue  # another hook has just picked it up
        if request.asked_at < time.time() - _NOTES_LAST:
            path.unlink(missing_ok=True)
        else:
            found.append((path, request))
    return found


def _pick_up_note(saved_at: float) -> ClipRequest | None:
    """What was asked for when the recorder began to save at `saved_at`, which is known to the second."""
    fitting = [(path, request) for path, request in _notes() if request.asked_at <= saved_at + 1.0]
    for path, _request in fitting:
        path.unlink(missing_ok=True)
    return fitting[-1][1] if fitting else None


def _wait_for_hooks_to_read(patience: float) -> None:
    """The recorder saves one clip at a time and remembers one more signal, so a clip has to wait for the one before."""
    deadline = time.monotonic() + patience
    while _notes() and time.monotonic() < deadline:
        time.sleep(0.05)


def _request(trigger: str, game: str | None, lookback: float | None, tail: float | None) -> ClipRequest:
    now = time.time()
    return ClipRequest(trigger, game or "", now - lookback if lookback else 0.0, now - (tail or 0.0), now)


def write_pending_trigger(
    trigger: str,
    game_override: str | None = None,
    trim_seconds: float | None = None,
    trim_tail: float | None = None,
) -> None:
    """Tell the hook what the next file is: a clip from `trim_seconds` to `trim_tail` seconds ago."""
    _leave_note(_request(trigger, game_override, trim_seconds, trim_tail))


def recorder_log_path() -> Path:
    directory = cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "recorder.log"


def read_recorder_log_tail(max_lines: int = 12, *, latest_run_only: bool = False) -> str:
    """Return the last lines gpu-screen-recorder printed, for error reporting."""
    try:
        lines = recorder_log_path().read_text(encoding="utf-8", errors="ignore").strip().splitlines()
    except OSError:
        return ""
    if latest_run_only:
        for index in range(len(lines) - 1, -1, -1):
            if lines[index].startswith("--- "):
                lines = lines[index + 1 :]
                break
    return "\n".join(lines[-max_lines:])


def _is_recorder_process(pid: int) -> bool:
    """True only if `pid` is really gpu-screen-recorder, so a recycled PID never receives our signals."""
    argv = sysinfo.process_argv(pid)
    if not argv:
        return False
    return Path(argv[0]).name.startswith("gpu-screen-recorder")


def read_recorder_pid() -> int | None:
    """PID of a running gpu-screen-recorder started by Clipz (Linux). None for the ffmpeg backend."""
    if not sysinfo.IS_LINUX:
        return None
    pfile = pid_file_path()
    if not pfile.is_file():
        return None
    try:
        pid = int(pfile.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None
    if not sysinfo.pid_exists(pid):
        return None
    return pid if _is_recorder_process(pid) else None


def _signal_for_seconds(seconds: float | None) -> int:
    """The signal that makes gpu-screen-recorder save at least this much. Without a length, it saves all it has."""
    rtmin = getattr(signal, "SIGRTMIN", None)
    if seconds is None or rtmin is None:
        return signal.SIGUSR1
    if seconds <= 10:
        return rtmin + 1
    if seconds <= 30:
        return rtmin + 2
    if seconds <= 60:
        return rtmin + 3
    if seconds <= 300:
        return rtmin + 4
    if seconds <= 600:
        return rtmin + 5
    return signal.SIGUSR1


def trigger_save_clip(
    *,
    trigger: str = "Manual",
    seconds: int | None = None,
    game_override: str | None = None,
    lookback: float | None = None,
    tail: float | None = None,
) -> bool:
    """Save a clip of the last `seconds`, or of as much as the user wants a clip to be. False without a recorder.

    With `lookback` it starts that many seconds ago and, with `tail`, ends that many seconds ago.
    """
    return save_clip(_request(trigger, game_override, lookback or seconds, tail))


def save_clip(request: ClipRequest) -> bool:
    """Ask the running recorder for a clip. False when there is none."""
    pid = read_recorder_pid()
    if pid is None:
        # The ffmpeg buffer belongs to the daemon, which listens to requests.
        from .ffbuffer import send_control

        reply = send_control({"cmd": "save", "clip": asdict(request)})
        return bool(reply and reply.get("ok"))
    _wait_for_hooks_to_read(2.0)
    now = time.time()
    note = _leave_note(replace(request, end=request.end or request.asked_at, asked_at=now))
    try:
        os.kill(pid, _signal_for_seconds(now - request.start if request.start else None))
    except OSError:
        note.unlink(missing_ok=True)
        return False
    return True


def toggle_regular_recording() -> bool:
    """Send SIGRTMIN to start/stop continuous recording alongside replay mode."""
    pid = read_recorder_pid()
    rtmin = getattr(signal, "SIGRTMIN", None)
    if pid is None:
        from .ffbuffer import send_control

        reply = send_control({"cmd": "record_toggle"})
        return bool(reply and reply.get("ok"))
    if rtmin is None:
        return False
    try:
        os.kill(pid, rtmin)
        return True
    except OSError:
        return False


def take_screenshot(cfg: dict[str, Any]) -> Path:
    """Save a picture of the screen to the library folder, named after the active game."""
    ctx = detect_active_context(cfg)
    staging = expand_path(str(cfg.get("general", {}).get("staging_dir", "")))
    staging.mkdir(parents=True, exist_ok=True)
    tmp_shot = staging / f"shot_{int(time.time())}.png"

    recorder = cfg.get("recorder", {})
    target = str(recorder.get("capture_target", "screen"))
    if sysinfo.IS_MACOS:
        macos.screenshot(tmp_shot, display=macos.display_number(target), cursor=bool(recorder.get("capture_cursor", True)))
    elif sysinfo.IS_LINUX and not uses_gsr(cfg) and linux_capture.screenshot(cfg, tmp_shot):
        pass
    elif sysinfo.IS_LINUX and shutil.which("gpu-screen-recorder"):
        res = subprocess.run(
            ["gpu-screen-recorder", "-w", target, "-o", str(tmp_shot)],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        if res.returncode != 0 or not tmp_shot.is_file():
            raise RuntimeError(f"Screenshot failed: {res.stderr.strip()}")
    elif sysinfo.IS_LINUX and shutil.which("grim"):
        res = subprocess.run(["grim", str(tmp_shot)], capture_output=True, text=True, timeout=10.0, check=False)
        if res.returncode != 0 or not tmp_shot.is_file():
            raise RuntimeError(f"grim screenshot failed: {res.stderr.strip()}")
    elif sysinfo.IS_LINUX and os.environ.get("WAYLAND_DISPLAY"):
        from .dbus_wire import portal_screenshot

        if not portal_screenshot(tmp_shot):
            raise RuntimeError("Wayland screenshot failed via desktop portal.")
    else:
        from .ffbuffer import ffmpeg_path, take_ffmpeg_screenshot

        if not ffmpeg_path():
            raise RuntimeError(f"Screenshots need ffmpeg. {sysinfo.ffmpeg_install_hint()}")
        take_ffmpeg_screenshot(tmp_shot)
    dest = move_and_name_clip(tmp_shot, cfg, game_name=ctx.game_name, trigger="Screenshot")
    notify("Screenshot saved", ctx.game_name, enabled=bool(cfg.get("general", {}).get("notify", True)))
    return dest


_KEYFRAMES = 2.0  # seconds from one to the next. A cut that keeps the quality can only begin at one of them.


def _cut_to(clip: Path, start: float, end: float, ended_at: float, *, spare: float = _KEYFRAMES) -> float:
    """Cut a file that ended at `ended_at` down to `start` until `end`, and return when it ends now.

    A beginning that is less than `spare` seconds too early stays, and so does everything if something goes wrong.
    """
    try:
        duration = probe_media(clip).duration_sec
        began_at = ended_at - duration
        first, last = max(0.0, start - began_at), min(duration, end - began_at)
        first = first if first >= spare else 0.0
        last = last if duration - last >= 0.5 else duration
        if last - first < 1.0 or last - first == duration:
            return ended_at
        shorter = clip.with_name(f".{clip.stem}.trim{clip.suffix}")
        trim_clip(clip, first, last, output_path=shorter)
        if shorter.is_file() and shorter.stat().st_size > 0:
            shorter.replace(clip)
            return began_at + last
    except Exception as exc:  # noqa: BLE001 (a failed cut must never lose the clip)
        print(f"[clipz] The clip could not be cut to the highlight and stays longer: {exc}", flush=True)
    return ended_at


def _time_in_name(file: Path) -> float:
    """When the recorder began to save a file, to the second, or 0."""
    found = re.search(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d", file.name)
    try:
        return time.mktime(time.strptime(found.group(), "%Y-%m-%d_%H-%M-%S")) if found else 0.0
    except (OverflowError, ValueError):
        return 0.0


def _spoken_duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    parts = [f"{value} {unit}{'' if value == 1 else 's'}" for value, unit in ((minutes, "minute"), (rest, "second")) if value]
    return " ".join(parts) or "less than a second"


def handle_post_save_hook(
    saved_file: Path,
    clip_type: str,
    cfg: dict[str, Any],
    db: ClipDatabase | None = None,
    *,
    request: ClipRequest | None = None,
    ended_at: float = 0.0,
) -> dict[str, Any]:
    """Name, organize, probe and index a finished file, then keep the library within its size limit.

    gpu-screen-recorder calls this through `clipz hook` (`-sc`). The ffmpeg buffer calls it directly, and knows what was
    asked for and when the file really ends.
    """
    trigger = {"regular": "Recording", "screenshot": "Screenshot"}.get(clip_type, "Manual")
    if clip_type == "replay":
        saved_at = _time_in_name(saved_file)
        request = request or _pick_up_note(saved_at or time.time())
        ended_at = ended_at or max(request.asked_at if request else 0.0, saved_at) or time.time()
        if request:
            trigger, usual = request.trigger, clip_seconds(cfg)
            ended_at = _cut_to(saved_file, *request.window(usual), ended_at, spare=_KEYFRAMES if request.start else 4.0)
    ended_at = ended_at or saved_file.stat().st_mtime
    game_name = canonical_game(request.game if request else "") or detect_active_context(cfg).game_name
    final_path = move_and_name_clip(saved_file, cfg, game_name=game_name, trigger=trigger)
    info = probe_media(final_path)
    thumb = generate_thumbnail(final_path) if final_path.suffix.lower() in {".mp4", ".mkv", ".webm"} else None

    database = db or ClipDatabase()
    clip_id = database.add_clip(
        filepath=final_path,
        game=game_name,
        trigger_type=trigger,
        duration_sec=info.duration_sec,
        size_bytes=info.size_bytes,
        width=info.width,
        height=info.height,
        fps=info.fps,
        audio_tracks=info.audio_tracks,
        thumbnail_path=str(thumb) if thumb else "",
        marks=marks_between(ended_at - info.duration_sec, ended_at, game_name) if info.duration_sec else None,
    )

    general = cfg.get("general", {})
    if general.get("auto_cleanup", True):
        enforce_storage_quota(database, float(general.get("max_storage_gb", 50.0)))

    notify(
        "Clip saved" if trigger == "Manual" else f"Clip saved: {trigger}",
        f"{game_name}, {_spoken_duration(info.duration_sec)}" if info.duration_sec else game_name,
        enabled=bool(general.get("notify", True)),
    )
    return {
        "id": clip_id,
        "filepath": str(final_path),
        "game": game_name,
        "trigger": trigger,
        "duration_sec": info.duration_sec,
        "size_bytes": info.size_bytes,
    }


class ReplayDaemon:
    """Manages the gpu-screen-recorder child process with optional game-only auto-start."""

    warning = ""
    stopped_by_user = False
    waiting = False

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.proc: subprocess.Popen[bytes] | None = None
        self.staging_dir = expand_path(str(cfg.get("general", {}).get("staging_dir", "")))
        self._hold = self._holds = clip_seconds(cfg)  # how many seconds are wanted, and how many it was started with
        self.sounds = [str(track) for track in cfg.get("recorder", {}).get("audio_tracks", []) if str(track).strip()]

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def hold(self, seconds: int) -> None:
        """Keep at least this much. The recorder has to start again for more, see restart_reason()."""
        self._hold = max(clip_seconds(self.cfg), seconds)

    def is_recording(self) -> bool:
        """Whether a continuous recording is being written. Its file is all there is to see of it."""
        try:
            return any(time.time() - path.stat().st_mtime < 5.0 for path in self.staging_dir.glob("Video_*"))
        except OSError:
            return False

    def restart_reason(self) -> str:
        if self._hold <= self._holds or self.is_recording():
            return ""
        return f"clips of this game need the last {self._hold} seconds"

    def stop_reason(self) -> str:
        return read_recorder_log_tail(6, latest_run_only=True) or "gpu-screen-recorder stopped unexpectedly"

    @staticmethod
    def _stop_orphan() -> None:
        """A previous daemon killed hard leaves its recorder running; stop it before starting a new one."""
        orphan = read_recorder_pid()
        if orphan is None or not sysinfo.IS_LINUX:
            return
        for sig, wait_sec in ((signal.SIGINT, 5.0), (signal.SIGKILL, 2.0)):
            try:
                os.kill(orphan, sig)
            except OSError:
                break
            deadline = time.monotonic() + wait_sec
            while time.monotonic() < deadline and read_recorder_pid() == orphan:
                time.sleep(0.1)
            if read_recorder_pid() != orphan:
                break
        pid_file_path().unlink(missing_ok=True)

    def start(self) -> int:
        if self.is_running() and self.proc:
            return self.proc.pid
        self._stop_orphan()
        if not shutil.which("gpu-screen-recorder"):
            raise RuntimeError(
                "gpu-screen-recorder is not installed. On Arch and CachyOS, run: sudo pacman -S gpu-screen-recorder"
            )
        self._holds = self._hold
        cmd = build_gsr_command(self.cfg, self.staging_dir, resolve_hook_script(), hold=self._holds)
        try:
            return self._launch(cmd)
        except RuntimeError:
            # Older versions follow the content only on X11 and through the portal, which would ask the user again.
            if "-fm" not in cmd or cmd[cmd.index("-w") + 1] == "portal":
                raise
            at = cmd.index("-fm")
            return self._launch([*cmd[:at], *cmd[at + 2 :]])

    def _launch(self, cmd: list[str]) -> int:
        log_file = recorder_log_path()
        if log_file.is_file() and log_file.stat().st_size > 512 * 1024:
            log_file.write_text("", encoding="utf-8")
        with log_file.open("ab") as log:
            log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting: {' '.join(cmd)}\n".encode())
            log.flush()
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        # A bad flag, missing GPU permission or busy capture target makes gpu-screen-recorder exit right away.
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            code = self.proc.poll()
            if code is not None:
                self.proc = None
                detail = read_recorder_log_tail(6, latest_run_only=True) or "no output"
                raise RuntimeError(f"gpu-screen-recorder exited immediately (code {code}):\n{detail}")
            time.sleep(0.1)
        pid_file_path().write_text(str(self.proc.pid), encoding="utf-8")
        return self.proc.pid

    def stop(self) -> None:
        if self.is_running() and self.proc:
            _wait_for_hooks_to_read(5.0)  # it would forget a clip that it has not begun to save
            try:
                self.proc.send_signal(signal.SIGINT)
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            except ProcessLookupError:
                pass
            if sysinfo.appimage_path():
                _wait_for_hooks()
        self.proc = None
        pid_file_path().unlink(missing_ok=True)


def _hook_pids() -> list[int]:
    """Running `clipz-hook` processes of this very installation."""
    folder = str(sysinfo.install_dir())
    found = []
    for pid in sysinfo.list_pids():
        argv = sysinfo.process_argv(pid) or []
        if any(arg.startswith(folder) and Path(arg).name.startswith("clipz") for arg in argv[:2]) and (
            "hook" in argv[1:3] or any(Path(arg).name == "clipz-hook" for arg in argv[:2])
        ):
            found.append(pid)
    return found


def _wait_for_hooks(patience: float = 30.0) -> None:
    """Let clips that were saved last reach the library. An AppImage takes its files away as soon as this process ends."""
    deadline = time.monotonic() + patience
    quiet_since = time.monotonic()
    while time.monotonic() < deadline and time.monotonic() - quiet_since < 0.6:
        if _hook_pids():
            quiet_since = time.monotonic()
        time.sleep(0.1)


def recorder_unavailable_reason(cfg: dict[str, Any] | None = None) -> str | None:
    """A human-readable reason no replay backend can run here, or None when one can.

    A missing macOS permission is not one: the daemon asks for it, reports it and starts recording once it is there.
    """
    if sysinfo.IS_LINUX and shutil.which("gpu-screen-recorder"):
        return None
    own_input = str((cfg or {}).get("recorder", {}).get("ffmpeg_input", "")).strip()
    if sysinfo.IS_LINUX and os.environ.get("WAYLAND_DISPLAY") and not own_input:
        from . import qt_capture

        if not shutil.which("ffmpeg"):
            return f"ffmpeg was not found. {sysinfo.ffmpeg_install_hint()}"
        if qt_capture.can_capture_wayland() or linux_capture.methods(cfg or {}):
            return None
        return "Clipz cannot record this desktop. Reinstall Clipz, or install gpu-screen-recorder."
    if shutil.which("ffmpeg"):
        return None
    if sysinfo.IS_LINUX:
        return f"ffmpeg was not found. {sysinfo.ffmpeg_install_hint()}"
    return f"ffmpeg was not found. {sysinfo.ffmpeg_install_hint()}"


def uses_gsr(cfg: dict[str, Any]) -> bool:
    """Whether gpu-screen-recorder records: if the user wants it, or if Clipz's own recorder can't use the encoder here."""
    backend = str(cfg.get("recorder", {}).get("backend", "auto"))
    if not (sysinfo.IS_LINUX and shutil.which("gpu-screen-recorder") and backend in ("auto", "gsr")):
        return False
    return backend == "gsr" or not (linux_capture.methods(cfg) and linux_capture.encodes() and shutil.which("ffmpeg"))


def create_replay_backend(cfg: dict[str, Any]) -> Any:
    """The ffmpeg segment buffer, fed by Clipz's own recorder on Linux, or gpu-screen-recorder where that one is better."""
    if uses_gsr(cfg):
        return ReplayDaemon(cfg)
    from .ffbuffer import FFmpegReplayBuffer

    return FFmpegReplayBuffer(cfg)
