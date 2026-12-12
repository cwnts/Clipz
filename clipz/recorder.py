"""Replay buffer controller: gpu-screen-recorder on Linux, an ffmpeg segment buffer everywhere else."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from . import sysinfo
from .config import cache_dir, expand_path, runtime_dir
from .db import ClipDatabase
from .detector import detect_active_context
from .namer import move_and_name_clip
from .tools import enforce_storage_quota, generate_thumbnail, notify, probe_media, trim_clip


def pid_file_path() -> Path:
    rdir = runtime_dir()
    rdir.mkdir(parents=True, exist_ok=True)
    return rdir / "recorder.pid"


def pending_trigger_path() -> Path:
    rdir = runtime_dir()
    rdir.mkdir(parents=True, exist_ok=True)
    return rdir / "pending_trigger.json"


def resolve_hook_script() -> Path | None:
    """Locate the clipz-hook executable passed to gpu-screen-recorder -sc."""
    which = shutil.which("clipz-hook")
    if which:
        return Path(which)
    for candidate in (
        Path("/usr/bin/clipz-hook"),
        Path.home() / ".local" / "bin" / "clipz-hook",
        Path(__file__).resolve().parent.parent / "bin" / "clipz-hook",
    ):
        if candidate.is_file():
            return candidate
    return None


def build_gsr_command(cfg: dict[str, Any], staging_dir: Path, hook_script: Path | None = None) -> list[str]:
    """Construct verified gpu-screen-recorder CLI arguments from config."""
    rec = cfg.get("recorder", {})
    staging_dir.mkdir(parents=True, exist_ok=True)

    target = str(rec.get("capture_target", "screen"))
    fps = int(rec.get("fps", 60))
    container = str(rec.get("container", "mp4"))
    codec = str(rec.get("codec", "h264"))
    bitrate_mode = str(rec.get("bitrate_mode", "cbr"))
    quality = str(rec.get("quality", "20000"))
    replay_sec = max(2, int(rec.get("replay_seconds", 60)))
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

    if rec.get("low_power_amd", False):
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

    cmd.extend(["-o", str(staging_dir)])
    return cmd


def write_pending_trigger(
    trigger: str,
    game_override: str | None = None,
    trim_seconds: float | None = None,
    trim_tail: float | None = None,
) -> None:
    """Record the trigger metadata briefly so the post-save hook names the clip accurately."""
    payload = {
        "trigger": trigger,
        "game_override": game_override or "",
        "trim_seconds": float(trim_seconds) if trim_seconds else 0.0,
        "trim_tail": float(trim_tail) if trim_tail else 0.0,
        "timestamp": time.time(),
    }
    pending_trigger_path().write_text(json.dumps(payload), encoding="utf-8")


def consume_pending_trigger_details(max_age_sec: float = 15.0) -> tuple[str, str, float, float]:
    """Consume recent trigger metadata: (trigger, game_override, trim_start, trim_tail); defaults to ('Manual', '', 0, 0)."""
    path = pending_trigger_path()
    if not path.is_file():
        return "Manual", "", 0.0, 0.0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.unlink(missing_ok=True)
        ts = float(data.get("timestamp", 0.0))
        if time.time() - ts <= max_age_sec:
            return (
                str(data.get("trigger") or "Manual"),
                str(data.get("game_override") or ""),
                max(0.0, float(data.get("trim_seconds") or 0.0)),
                max(0.0, float(data.get("trim_tail") or 0.0)),
            )
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return "Manual", "", 0.0, 0.0


def consume_pending_trigger(max_age_sec: float = 15.0) -> tuple[str, str]:
    """Consume recent trigger metadata if present and fresh; defaults to ('Manual', '')."""
    trigger, game, _start, _tail = consume_pending_trigger_details(max_age_sec)
    return trigger, game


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


def _signal_for_seconds(seconds: int | None) -> int:
    """Map requested replay duration to gpu-screen-recorder native signals."""
    if seconds is None:
        return signal.SIGUSR1
    rtmin = getattr(signal, "SIGRTMIN", None)
    if rtmin is None:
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
    """Signal the running gpu-screen-recorder replay buffer to save a clip immediately.

    `lookback` asks for a clip that starts that many seconds before now and, with `tail`, ends that many seconds
    before now: the next larger native save length is requested from the recorder and the post-save hook trims
    the clip to the exact window.
    """
    if lookback:
        seconds = int(lookback) + 1
    pid = read_recorder_pid()
    if pid is None:
        # ffmpeg backend (Windows, or Linux without gpu-screen-recorder): ask the daemon to save.
        write_pending_trigger(trigger=trigger, game_override=game_override, trim_seconds=lookback, trim_tail=tail)
        from .ffbuffer import send_control

        reply = send_control({"cmd": "save", "seconds": seconds})
        if reply and reply.get("ok"):
            return True
        pending_trigger_path().unlink(missing_ok=True)
        return False
    write_pending_trigger(trigger=trigger, game_override=game_override, trim_seconds=lookback, trim_tail=tail)
    sig = _signal_for_seconds(seconds)
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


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
    write_pending_trigger(trigger="Recording")
    try:
        os.kill(pid, rtmin)
        return True
    except OSError:
        return False


def take_screenshot(cfg: dict[str, Any]) -> Path:
    """Capture a fast GPU screenshot using gpu-screen-recorder or grim/scrot fallback."""
    ctx = detect_active_context(cfg)
    staging = expand_path(str(cfg.get("general", {}).get("staging_dir", "")))
    staging.mkdir(parents=True, exist_ok=True)
    tmp_shot = staging / f"shot_{int(time.time())}.png"

    target = str(cfg.get("recorder", {}).get("capture_target", "screen"))
    if sysinfo.IS_WINDOWS or not (shutil.which("gpu-screen-recorder") or shutil.which("grim")):
        from .ffbuffer import ffmpeg_path, take_ffmpeg_screenshot

        if not ffmpeg_path():
            raise RuntimeError("No screenshot backend found (install ffmpeg).")
        take_ffmpeg_screenshot(tmp_shot)
    elif shutil.which("gpu-screen-recorder"):
        res = subprocess.run(
            ["gpu-screen-recorder", "-w", target, "-o", str(tmp_shot)],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        if res.returncode != 0 or not tmp_shot.is_file():
            raise RuntimeError(f"Screenshot failed: {res.stderr.strip()}")
    elif shutil.which("grim"):
        res = subprocess.run(["grim", str(tmp_shot)], capture_output=True, text=True, timeout=10.0, check=False)
        if res.returncode != 0 or not tmp_shot.is_file():
            raise RuntimeError(f"grim screenshot failed: {res.stderr.strip()}")
    dest = move_and_name_clip(tmp_shot, cfg, game_name=ctx.game_name, trigger="Screenshot")
    notify("Screenshot Saved", f"{ctx.game_name} → {dest.name}", enabled=bool(cfg.get("general", {}).get("notify", True)))
    return dest


def _trim_to_window(clip: Path, start_back: float, end_back: float) -> None:
    """Cut a freshly saved clip to [end - start_back, end - end_back] (fast stream copy). Keeps the original on any problem."""
    try:
        duration = probe_media(clip).duration_sec
        start = max(0.0, duration - start_back)
        end = min(duration, duration - end_back)
        if end <= start + 0.5 or (start < 0.5 and duration - end < 0.5):
            return
        trimmed = clip.with_name(f".{clip.stem}.trim{clip.suffix}")
        trim_clip(clip, start, end, output_path=trimmed)
        if trimmed.is_file() and trimmed.stat().st_size > 0:
            trimmed.replace(clip)
    except Exception as exc:  # noqa: BLE001 (a failed trim must never lose the clip)
        print(f"[clipz] Could not trim clip to the highlight ({exc}); keeping the full buffer", flush=True)


def handle_post_save_hook(
    saved_file: Path,
    clip_type: str,
    cfg: dict[str, Any],
    db: ClipDatabase | None = None,
) -> dict[str, Any]:
    """Invoked by gpu-screen-recorder `-sc`: auto-name, organize, probe, thumbnail, index, and enforce quota."""
    trigger, game_override, trim_seconds, trim_tail = consume_pending_trigger_details()
    if clip_type == "regular" and trigger == "Manual":
        trigger = "Recording"
    elif clip_type == "screenshot":
        trigger = "Screenshot"

    if game_override:
        game_name = game_override
    else:
        ctx = detect_active_context(cfg)
        game_name = ctx.game_name

    if trim_seconds > 0:
        _trim_to_window(saved_file, trim_seconds, trim_tail)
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
    )

    general = cfg.get("general", {})
    if general.get("auto_cleanup", True):
        enforce_storage_quota(database, float(general.get("max_storage_gb", 50.0)))

    notify(
        f"Clip Saved ({trigger})",
        f"{game_name} — {final_path.name}",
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

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.proc: subprocess.Popen[bytes] | None = None
        self.staging_dir = expand_path(str(cfg.get("general", {}).get("staging_dir", "")))

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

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
                "gpu-screen-recorder is not installed. On CachyOS, run: sudo pacman -S gpu-screen-recorder"
            )
        cmd = build_gsr_command(self.cfg, self.staging_dir, resolve_hook_script())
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
        self.proc = None
        pid_file_path().unlink(missing_ok=True)


def recorder_unavailable_reason(cfg: dict[str, Any] | None = None) -> str | None:
    """A human-readable reason no replay backend can run here, or None when one can."""
    if sysinfo.IS_LINUX and shutil.which("gpu-screen-recorder"):
        return None
    if shutil.which("ffmpeg"):
        return None
    if sysinfo.IS_WINDOWS:
        return "ffmpeg was not found. Reinstall Clipz (it bundles ffmpeg) or run: winget install Gyan.FFmpeg"
    return "No recorder found. Install gpu-screen-recorder (recommended): sudo pacman -S gpu-screen-recorder"


def create_replay_backend(cfg: dict[str, Any]) -> Any:
    """gpu-screen-recorder on Linux when present, otherwise the ffmpeg segment buffer."""
    backend = str(cfg.get("recorder", {}).get("backend", "auto"))
    if sysinfo.IS_LINUX and shutil.which("gpu-screen-recorder") and backend in ("auto", "gsr"):
        return ReplayDaemon(cfg)
    from .ffbuffer import FFmpegReplayBuffer

    return FFmpegReplayBuffer(cfg)
