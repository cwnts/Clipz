"""Command-line interface for Clipz."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

from . import __version__, sysinfo
from .autoclip import AutoClipEngine, install_cs2_gsi_config
from .config import config_path, expand_path, load_config
from .daemon import DaemonLock, stop_requested, write_status
from .db import ClipDatabase
from .detector import detect_active_context, find_cs2_cfg_dir, games_on_this_computer, running_game
from .doctor import run_doctor
from .games_live import PROFILES, in_words, settings_for
from .games_live.base import RunningGame
from .macos import PermissionNeeded
from .moments import ClipRequest, clip_seconds
from .overlay import write_auto_clip_event
from .recorder import (
    create_replay_backend,
    handle_post_save_hook,
    save_clip,
    take_screenshot,
    toggle_regular_recording,
    trigger_save_clip,
)
from .tools import (
    compress_for_target_size,
    enforce_storage_quota,
    export_gif,
    notify,
    process_audio_tracks,
    trim_clip,
)
from .webui import create_ui_server


class _Finisher:
    """Turns saved files into library clips in the background, so that neither recording nor requests wait for it."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self._cfg = cfg
        self._workers: list[threading.Thread] = []

    def add(self, path: Path, clip_type: str, request: ClipRequest | None = None, ended_at: float = 0.0) -> None:
        self._workers = [worker for worker in self._workers if worker.is_alive()]
        worker = threading.Thread(target=self._finish, args=(path, clip_type, request, ended_at), name="clipz-save")
        self._workers.append(worker)
        worker.start()

    def _finish(self, path: Path, clip_type: str, request: ClipRequest | None, ended_at: float) -> None:
        from .ffbuffer import finish_recording

        try:
            if clip_type == "regular":
                ended_at = path.stat().st_mtime
                path = finish_recording(path)
            handle_post_save_hook(path, clip_type, self._cfg, request=request, ended_at=ended_at)
        except Exception as exc:  # noqa: BLE001 (report, never crash the daemon)
            print(f"[clipz] Could not finish saving {path.name}: {exc}", file=sys.stderr, flush=True)

    def wait(self) -> None:
        for worker in self._workers:
            worker.join()


def _start_control_server(cfg: dict[str, Any], replay: Any, finisher: _Finisher) -> Any:
    """The ffmpeg backend is controlled through a loopback server (gpu-screen-recorder uses signals instead)."""
    from .ffbuffer import ControlServer, FFmpegReplayBuffer

    if not isinstance(replay, FFmpegReplayBuffer):
        return None

    def _handle(request: dict[str, Any]) -> dict[str, Any]:
        command = request.get("cmd")
        if command == "ping":
            return {"ok": True}
        if command == "save":
            clip = ClipRequest.from_dict(request.get("clip") or {})
            path, ended_at = replay.save_stretch(*clip.window(clip_seconds(cfg)))
            finisher.add(path, "replay", clip, ended_at)
            return {"ok": True, "file": path.name}
        if command == "record_toggle":
            finished = replay.toggle_recording()
            if finished is not None:
                finisher.add(finished, "regular")
            return {"ok": True, "recording": replay.is_recording()}
        return {"ok": False, "error": f"unknown command {command!r}"}

    server = ControlServer(_handle)
    server.start()
    return server


_HANGS_AFTER = 60.0  # seconds. No step of the daemon takes that long, not even starting the recorder


def _cmd_daemon(cfg: dict[str, Any], with_ui: bool) -> int:
    from .ffbuffer import SharingRefused

    lock = DaemonLock()
    if not lock.acquire():
        print("[clipz] The Clipz recorder is already running, so there is nothing to do.", file=sys.stderr, flush=True)
        return 0

    replay = create_replay_backend(cfg)
    finisher = _Finisher(cfg)
    control = _start_control_server(cfg, replay, finisher)
    stop_event = threading.Event()

    def _on_auto_trigger(request: ClipRequest) -> None:
        if not save_clip(request):
            print(f"[clipz] {request.trigger} detected, but the replay buffer is not running.", file=sys.stderr, flush=True)
            return
        try:
            write_auto_clip_event(request.game, request.trigger)
        except OSError as exc:
            print(f"[clipz] The overlay could not be told: {exc}", file=sys.stderr, flush=True)

    autoclip = AutoClipEngine(cfg, on_trigger=_on_auto_trigger)
    ui_server = None

    def _handle_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_sig)
            except (OSError, ValueError):
                pass

    only_when_gaming = bool(cfg.get("recorder", {}).get("only_record_when_gaming", False))
    poll_sec = max(1.0, float(cfg.get("recorder", {}).get("game_poll_interval_sec", 3.0)))
    started_at = time.time()
    recorder_error = ""
    failures = 0
    next_attempt = 0.0
    last_recorder_start = 0.0
    last_detect = float("-inf")
    wants_recording = not only_when_gaming
    paused_by_user = False  # stopped from the macOS menu bar, or refused on Wayland: stay stopped until the next game or restart
    longest_wait = 10.0 if sysinfo.IS_MACOS else 60.0  # Macs wake up often, and nobody waits a minute after that
    playing: RunningGame | None = None

    one_at_a_time, quiet = threading.Lock(), threading.Event()
    trying = False  # to start the recorder: it may run already, but nobody knows yet if it stays
    came_round = time.monotonic()  # when the loop below began its last round

    gpu: dict[str, Any] = {}  # read once: asking again and again keeps a laptop's second graphics card awake

    def _publish() -> None:
        with one_at_a_time:
            _write_the_status()

    def _keep_publishing() -> None:
        """Starting the recorder or setting up a game can take a while, and the app wants to know what is going on."""
        nonlocal gpu
        gpu = {key: value for key, value in sysinfo.gpu_summary().items() if key == "name"}
        while not quiet.wait(1.0):
            if time.monotonic() - came_round < _HANGS_AFTER:  # or else the app should notice that nothing comes any more
                _publish()

    def _write_the_status() -> None:
        game, process = playing, replay.proc if replay.is_running() and not trying else None
        if process:
            state = "starting" if replay.waiting else "recording"
        elif recorder_error:
            state = "error"
        elif only_when_gaming and not wants_recording:
            state = "waiting_for_game"
        else:
            state = "starting"
        write_status(
            {
                "started_at": started_at,
                "game": {"name": game.name, "app_id": game.app_id, "since": game.since} if game else None,
                "gpu": gpu,
                "recorder": {
                    "state": state,
                    "running": process is not None,
                    "pid": process.pid if process else None,
                    "error": recorder_error,
                    "game": game.name if game else "",
                    "replay_seconds": int(cfg.get("recorder", {}).get("replay_seconds", 60)),
                    "eco_mode": str(cfg.get("recorder", {}).get("gpu_eco_mode", "auto")),
                    "only_when_gaming": only_when_gaming,
                    "warning": replay.warning if process else "",
                    "sound": list(replay.sounds) if process else [],
                },
                "autoclip": autoclip.status(),
            }
        )

    def _follow_the_game() -> None:
        nonlocal playing
        try:
            playing = running_game(cfg)
        except Exception as exc:  # noqa: BLE001 (looking for a game must never take the recorder down)
            playing = None
            print(f"[clipz] Game detection failed: {exc}", file=sys.stderr, flush=True)
        autoclip.follow(playing)
        replay.hold(autoclip.hold)

    def _ensure_game_configs() -> None:
        if not cfg.get("autoclip", {}).get("auto_install_game_configs", True):
            return
        from . import integrations

        try:
            for status, path in integrations.ensure_all(cfg):
                print(f"[clipz] Set up {status.name} auto-clipping: {path}", flush=True)
        except Exception as exc:  # noqa: BLE001 (game detection must never take the recorder down)
            print(f"[clipz] Game detection failed: {exc}", file=sys.stderr, flush=True)

    def _back_off(error: str) -> float:
        """When to try again after `error`, which is reported once however often it repeats."""
        nonlocal recorder_error, failures
        if error != recorder_error:
            print(f"[clipz] Replay buffer failed to start: {error}", file=sys.stderr, flush=True)
        failures += 1
        recorder_error = error
        return time.monotonic() + min(longest_wait, 2.0 * 2 ** min(failures - 1, 8))

    last_game_scan = 0.0
    _publish()
    publisher = threading.Thread(target=_keep_publishing, daemon=True, name="clipz-status")
    publisher.start()
    try:
        if control is not None:
            for leftover in replay.leftover_recordings():
                print(f"[clipz] Finishing {leftover.name} from an earlier session", flush=True)
                nobody_knows = str(cfg.get("naming", {}).get("fallback_game_name", "Desktop"))
                finisher.add(leftover, "regular", ClipRequest(game=nobody_knows))
        autoclip.start()
        if with_ui:
            host = str(cfg["general"]["ui_host"])
            port = int(cfg["general"]["ui_port"])
            try:
                ui_server = create_ui_server(host, port)
            except OSError as exc:
                print(f"[clipz] The web page is not available on {host}:{port}: {exc}", file=sys.stderr, flush=True)
            else:
                threading.Thread(target=ui_server.serve_forever, daemon=True, name="clipz-ui").start()
                print(f"[clipz] The web page is at http://{host}:{port}", flush=True)

        was_running = False
        while not stop_event.is_set():
            now = came_round = time.monotonic()
            if now - last_game_scan >= 60.0:
                last_game_scan = now
                _ensure_game_configs()
            if now - last_detect >= poll_sec:
                last_detect = now
                _follow_the_game()
                wants_recording = playing is not None or not only_when_gaming

            if replay.is_running() and time.monotonic() - last_recorder_start >= 30.0:
                failures = 0  # it has proven stable
            if was_running and not replay.is_running():
                reason = replay.stop_reason()
                print("[clipz] Recorder stopped unexpectedly.", file=sys.stderr, flush=True)
                replay.stop()
                if replay.stopped_by_user:
                    paused_by_user, recorder_error = True, reason
                elif time.monotonic() - last_recorder_start < 30.0:
                    next_attempt = _back_off(reason)  # it barely lived: wait a little instead of flapping
            elif replay.is_running() and (reason := replay.restart_reason()):
                print(f"[clipz] Starting the replay buffer afresh: {reason}", flush=True)
                replay.stop()
            was_running = replay.is_running()
            if control is not None and (ended := replay.ended_recording()):
                print("[clipz] The recording ended on its own; saving what there is", file=sys.stderr, flush=True)
                finisher.add(ended, "regular")

            if wants_recording and not replay.is_running():
                if time.monotonic() >= next_attempt and not paused_by_user:
                    trying = True
                    try:
                        pid = replay.start()
                    except PermissionNeeded as exc:
                        _back_off(str(exc))
                        next_attempt = time.monotonic() + 3.0  # the user may be flipping the switch right now
                    except SharingRefused as exc:
                        _back_off(str(exc))
                        paused_by_user = True
                    except RuntimeError as exc:
                        next_attempt = _back_off(str(exc))
                    else:
                        recorder_error = ""
                        last_recorder_start = time.monotonic()
                        was_running = True
                        reason = f"started for {playing.name}" if playing else "started"
                        print(f"[clipz] Replay buffer {reason} (PID {pid})", flush=True)
                    finally:
                        trying = False
            elif not wants_recording:
                recorder_error = ""
                failures = 0
                paused_by_user = False
                if replay.is_running():
                    replay.stop()
                    was_running = False
                    print("[clipz] No game is running, so the replay buffer is paused", flush=True)

            _publish()
            if stop_requested():
                stop_event.set()
            stop_event.wait(1.0)
    finally:
        quiet.set()
        publisher.join()  # nothing may write a status any more once the next daemon can start
        autoclip.stop()
        if control is not None:
            control.stop()
            if recording := replay.stop_recording():
                finisher.add(recording, "regular")
        replay.stop()
        finisher.wait()  # never cut a clip off while it is being named and indexed
        if ui_server:
            ui_server.shutdown()
            ui_server.server_close()
        lock.release()
    return 0


def _list_games(cfg: dict[str, Any], *, install: bool) -> None:
    """Every game that Clipz can clip by itself: whether it is here, what is caught, and what is left to do."""
    from . import integrations

    if install:
        for status, path in integrations.ensure_all(cfg):
            print(f"Set up {status.name}: {path}")
    setups = {status.name: status for status in integrations.detect(cfg)}
    here = {game.name for game in games_on_this_computer(cfg)} | {name for name, status in setups.items() if status.found}
    for heading, found in (("On this computer", True), ("Not found here", False)):
        profiles = [profile for profile in PROFILES if (profile.name in here) == found]
        print(f"{heading}:" if profiles else f"{heading}: none")
        for profile in profiles:
            print(f"  {profile.name:<26} {in_words(settings_for(cfg, profile.name))}")
            setup = setups.get(profile.name)
            if not found:
                continue
            if not profile.here():
                print(f"{'':<28} Clipz cannot hear it on this system")
            elif setup and setup.state != "installed":
                print(f"{'':<28} {integrations.STATE_LABELS[setup.state]}. Run: clipz games --install")
            elif note := (setup.integration.note if setup else profile.setup):
                print(f"{'':<28} {note}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clipz",
        description="Clipz saves the last moments of your game. Everything stays on this computer.",
    )
    p.add_argument("--version", action="version", version=f"clipz {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("app", help="Open the desktop app")
    a.add_argument("--background", action="store_true", help="Start hidden in the tray or menu bar")

    d = sub.add_parser("daemon", help="Run the background recorder: the replay buffer and automatic clips")
    d.add_argument("--no-ui", action="store_true", help="Do not serve the web page")

    s = sub.add_parser("save", help="Save a clip of the last moments")
    s.add_argument("--seconds", type=int, default=None, help="Length of the clip (10, 30, 60, 300 or 600)")
    s.add_argument("--label", default="Manual", help="Label that goes into the file name")

    sub.add_parser("record-toggle", help="Start or stop a continuous recording")
    sub.add_parser("screenshot", help="Save a screenshot, named after the active game")

    b = sub.add_parser("bookmark", help="Bookmark this moment of the current game")
    b.add_argument("label", nargs="?", default="Highlight", help="Bookmark label")

    u = sub.add_parser("ui", help="Serve the library as a web page on this computer")
    u.add_argument("--open", action="store_true", help="Open it in the browser")

    ls = sub.add_parser("list", help="List the clips in the library")
    ls.add_argument("--game", default=None, help="Only this game")
    ls.add_argument("--favorites", action="store_true", help="Only favorites")

    tr = sub.add_parser("trim", help="Trim a clip")
    tr.add_argument("file", type=Path, help="Input clip path")
    tr.add_argument("--start", type=float, required=True, help="Start time in seconds")
    tr.add_argument("--end", type=float, required=True, help="End time in seconds")
    tr.add_argument("--exact", "--accurate", dest="accurate", action="store_true", help="Cut on the exact frame, which takes longer")
    tr.add_argument("-o", "--output", type=Path, default=None, help="Output file path")

    st = sub.add_parser("smart-trim", help="Automatically find the best action moments in a clip and trim to them")
    st.add_argument("file", type=Path, help="Input clip path")
    st.add_argument("--max-moments", type=int, default=3, help="Maximum action moments to keep (default: 3)")
    st.add_argument("--before", type=float, default=4.0, help="Seconds to keep before each action peak")
    st.add_argument("--after", type=float, default=2.5, help="Seconds to keep after each action peak")
    st.add_argument("-o", "--output", type=Path, default=None, help="Output file path")

    cp = sub.add_parser("compress", help="Make a clip small enough to share, for example 10 MB for Discord")
    cp.add_argument("file", type=Path, help="Input clip path")
    cp.add_argument("--target-mb", type=float, default=10.0, help="Largest file size in MB (default: 10)")
    cp.add_argument("--max-height", type=int, default=720, help="Largest picture height (default: 720, 0 keeps the original)")
    cp.add_argument("-o", "--output", type=Path, default=None, help="Output file path")

    au = sub.add_parser("audio", help="Mute the microphone, mix the tracks, mute everything or save the sound as MP3")
    au.add_argument("file", type=Path, help="Input clip path")
    au.add_argument("--mode", choices=["mute-mic", "mix", "mute-all", "extract-mp3"], required=True)
    au.add_argument("-o", "--output", type=Path, default=None, help="Output file path")

    gf = sub.add_parser("gif", help="Turn part of a clip into a GIF")
    gf.add_argument("file", type=Path, help="Input clip path")
    gf.add_argument("--start", type=float, default=0.0)
    gf.add_argument("--end", type=float, default=5.0)
    gf.add_argument("--fps", type=int, default=15)
    gf.add_argument("--width", type=int, default=640)
    gf.add_argument("-o", "--output", type=Path, default=None)

    cl = sub.add_parser("cleanup", help="Remove the oldest clips beyond the storage limit (never favorites)")
    cl.add_argument("--dry-run", action="store_true", help="Only show how many would go")

    sub.add_parser("doctor", help="Check this computer and explain what is missing")
    sub.add_parser("config-path", help="Show where config.toml is")

    gm = sub.add_parser("games", help="List the games that Clipz clips by itself, and what it catches in them")
    gm.add_argument("--install", action="store_true", help="Set up every game that has to be told about Clipz")

    gsi = sub.add_parser("cs2-gsi-install", help="Set up automatic clips for CS2 in a folder of your choice")
    gsi.add_argument(
        "--csgo-cfg-dir",
        type=Path,
        default=None,
        help="The cfg folder of CS2 (default: found through your Steam libraries)",
    )

    hk = sub.add_parser("hook", help="Used by gpu-screen-recorder after every saved clip")
    hk.add_argument("filepath", type=Path)
    hk.add_argument("clip_type", nargs="?", default="replay")

    return p


def main(argv: list[str] | None = None) -> int:
    sysinfo.setup_console()
    sysinfo.setup_bundled_tools()
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config()

    if args.command == "config-path":
        print(config_path())
        return 0
    if args.command == "doctor":
        print(run_doctor(cfg))
        return 0
    if args.command == "app":
        from .gui import launch_desktop_app

        try:
            return launch_desktop_app(["--background"] if args.background else [])
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    if args.command == "daemon":
        return _cmd_daemon(cfg, with_ui=not args.no_ui)
    if args.command == "save":
        ok = trigger_save_clip(trigger=args.label, seconds=args.seconds)
        if not ok:
            print("Error: the Clipz recorder is not running. Start it with: clipz daemon", file=sys.stderr)
            return 1
        print("Clip saved" if args.label == "Manual" else f"Clip saved: {args.label}")
        return 0
    if args.command == "record-toggle":
        if not toggle_regular_recording():
            print("Error: the Clipz recorder is not running. Start it with: clipz daemon", file=sys.stderr)
            return 1
        print("Continuous recording started or stopped")
        return 0
    if args.command == "screenshot":
        try:
            print(take_screenshot(cfg))
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "bookmark":
        ctx = detect_active_context(cfg)
        db = ClipDatabase()
        bid = db.add_bookmark(ctx.game_name, args.label)
        notify("Bookmark saved", f"{ctx.game_name}: {args.label}", enabled=bool(cfg["general"]["notify"]))
        print(f"Bookmark #{bid} saved for {ctx.game_name}: {args.label}")
        return 0
    if args.command == "ui":
        host = str(cfg["general"]["ui_host"])
        port = int(cfg["general"]["ui_port"])
        server = create_ui_server(host, port)
        url = f"http://{host}:{port}"
        print(f"The library is at {url} (Ctrl+C to stop)")
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    if args.command == "list":
        db = ClipDatabase()
        clips = db.list_clips(game=args.game, favorites_only=args.favorites)
        if not clips:
            print("No clips found.")
            return 0
        for c in clips:
            star = "★" if c["favorite"] else " "
            mb = (c["size_bytes"] or 0) / (1024 * 1024)
            print(f"{star} [{c['id']:>3}] {c['game']:<22} {c['trigger_type']:<14} {c['duration_sec']:>5.1f}s  {mb:>6.1f}MB  {c['filename']}")
        return 0
    if args.command == "trim":
        out = trim_clip(args.file, args.start, args.end, output_path=args.output, accurate=args.accurate)
        print(out)
        return 0
    if args.command == "smart-trim":
        from . import edit as clip_edit
        from . import tools as clip_tools

        info = clip_tools.probe_media(args.file)
        if info.duration_sec <= 0:
            print(f"Error: cannot read clip {args.file}", file=sys.stderr)
            return 1
        detector_fn = getattr(clip_tools, "detect_action_moments", None)
        found = detector_fn(args.file, max_moments=max(1, args.max_moments)) if callable(detector_fn) else []
        peaks = [float(at) for at, _label in found] or [
            clip_tools.pick_still_time(args.file, info.duration_sec, info.duration_sec * 0.6)
        ]
        ed = clip_edit.Edit(info.duration_sec)
        ed.keep_only(peaks, before=max(0.5, args.before), after=max(0.5, args.after))
        target = args.output or args.file.with_name(f"{args.file.stem}_highlights.mp4")
        out = clip_edit.export(args.file, ed, target)
        print(out)
        return 0
    if args.command == "compress":
        out = compress_for_target_size(args.file, target_mb=args.target_mb, output_path=args.output, max_height=args.max_height)
        print(out)
        return 0
    if args.command == "audio":
        out = process_audio_tracks(args.file, mode=args.mode, output_path=args.output)
        print(out)
        return 0
    if args.command == "gif":
        out = export_gif(args.file, args.start, args.end, output_path=args.output, fps=args.fps, width=args.width)
        print(out)
        return 0
    if args.command == "cleanup":
        db = ClipDatabase()
        removed = enforce_storage_quota(db, float(cfg["general"]["max_storage_gb"]), dry_run=args.dry_run)
        verb = "Would remove" if args.dry_run else "Removed"
        print(f"{verb} {len(removed)} old {'clip' if len(removed) == 1 else 'clips'}. Favorites always stay.")
        return 0
    if args.command == "games":
        _list_games(cfg, install=args.install)
        return 0
    if args.command == "cs2-gsi-install":
        if args.csgo_cfg_dir is not None:
            target_dir: Path = args.csgo_cfg_dir.expanduser()
        else:
            target_dir = find_cs2_cfg_dir() or expand_path(str(cfg["autoclip"]["cs2_gsi_config_dir"]))
        cfg_file = install_cs2_gsi_config(
            target_dir, str(cfg["autoclip"]["gsi_host"]), int(cfg["autoclip"]["gsi_port"])
        )
        print(f"Automatic clips for CS2 are set up in {cfg_file}")
        return 0
    if args.command == "hook":
        res = handle_post_save_hook(args.filepath, args.clip_type, cfg)
        print(res["filepath"])
        return 0

    return 1
