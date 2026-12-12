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

from . import __version__
from .autoclip import AutoClipEngine, install_cs2_gsi_config
from .config import config_path, expand_path, load_config
from .daemon import DaemonLock, stop_requested, write_status
from .db import ClipDatabase
from .detector import detect_active_context, find_cs2_cfg_dir
from .doctor import run_doctor
from .overlay import write_auto_clip_event
from .recorder import (
    _trim_to_window,
    create_replay_backend,
    handle_post_save_hook,
    read_recorder_log_tail,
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


def _start_control_server(replay: Any, cfg: dict[str, Any]) -> Any:
    """The ffmpeg backend is controlled through a loopback server (gpu-screen-recorder uses signals instead)."""
    from .ffbuffer import ControlServer, FFmpegReplayBuffer

    if not isinstance(replay, FFmpegReplayBuffer):
        return None

    workers: list[threading.Thread] = []

    def _spawn_finish(path: Path, clip_type: str, keep_seconds: float | None) -> None:
        worker = threading.Thread(target=_finish, args=(path, clip_type, keep_seconds), name="clipz-save")
        workers.append(worker)
        worker.start()

    def _finish(path: Path, clip_type: str, keep_seconds: float | None) -> None:
        try:
            if keep_seconds:
                _trim_to_window(path, float(keep_seconds), 0.0)
            handle_post_save_hook(path, clip_type, cfg)
        except Exception as exc:  # noqa: BLE001 (report, never crash the daemon)
            print(f"[clipz] Could not finish saving {path.name}: {exc}", file=sys.stderr, flush=True)

    def _handle(request: dict[str, Any]) -> dict[str, Any]:
        command = request.get("cmd")
        if command == "ping":
            return {"ok": True}
        if command == "save":
            seconds = request.get("seconds")
            path = replay.save(float(seconds) if seconds else None)
            _spawn_finish(path, "replay", seconds)
            return {"ok": True, "file": path.name}
        if command == "record_toggle":
            finished = replay.toggle_recording()
            if finished is not None:
                _spawn_finish(finished, "regular", None)
            return {"ok": True, "recording": replay.is_recording()}
        return {"ok": False, "error": f"unknown command {command!r}"}

    server = ControlServer(_handle)
    server.workers = workers  # type: ignore[attr-defined]
    server.start()
    return server


def _cmd_daemon(cfg: dict[str, Any], with_ui: bool) -> int:
    lock = DaemonLock()
    if not lock.acquire():
        print("[clipz] A Clipz daemon is already running; nothing to do.", file=sys.stderr, flush=True)
        return 0

    replay = create_replay_backend(cfg)
    control = _start_control_server(replay, cfg)
    stop_event = threading.Event()

    def _on_auto_trigger(game: str, label: str, lookback: float | None = None, tail: float | None = None) -> None:
        if not trigger_save_clip(trigger=label, game_override=game or None, lookback=lookback, tail=tail):
            print(
                f"[clipz] Auto-clip detected ({label}) but replay buffer is not running.",
                file=sys.stderr,
                flush=True,
            )
        try:
            write_auto_clip_event(game, label)
        except OSError as exc:
            print(f"[clipz] Unable to update the game overlay: {exc}", file=sys.stderr, flush=True)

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
    last_detect = 0.0
    wants_recording = not only_when_gaming
    game_name = ""

    def _publish() -> None:
        if replay.is_running():
            state = "recording"
        elif recorder_error:
            state = "error"
        elif only_when_gaming and not wants_recording:
            state = "waiting_for_game"
        else:
            state = "starting"
        write_status(
            {
                "started_at": started_at,
                "recorder": {
                    "state": state,
                    "running": replay.is_running(),
                    "pid": replay.proc.pid if replay.is_running() and replay.proc else None,
                    "error": recorder_error,
                    "game": game_name,
                    "replay_seconds": int(cfg.get("recorder", {}).get("replay_seconds", 60)),
                },
                "autoclip": autoclip.status(),
            }
        )

    def _ensure_game_configs() -> None:
        if not cfg.get("autoclip", {}).get("auto_install_game_configs", True):
            return
        from . import integrations

        try:
            for status, path in integrations.ensure_all(cfg):
                print(f"[clipz] Set up {status.name} auto-clipping: {path}", flush=True)
        except Exception as exc:  # noqa: BLE001 (game detection must never take the recorder down)
            print(f"[clipz] Game detection failed: {exc}", file=sys.stderr, flush=True)

    last_game_scan = 0.0
    try:
        autoclip.start()
        if with_ui:
            host = str(cfg["general"]["ui_host"])
            port = int(cfg["general"]["ui_port"])
            try:
                ui_server = create_ui_server(host, port)
            except OSError as exc:
                print(f"[clipz] Local web UI unavailable on {host}:{port}: {exc}", file=sys.stderr, flush=True)
            else:
                threading.Thread(target=ui_server.serve_forever, daemon=True, name="clipz-ui").start()
                print(f"[clipz] Local UI running at http://{host}:{port}", flush=True)

        was_running = False
        while not stop_event.is_set():
            now = time.monotonic()
            if now - last_game_scan >= 60.0:
                last_game_scan = now
                _ensure_game_configs()
            if only_when_gaming and now - last_detect >= poll_sec:
                last_detect = now
                ctx = detect_active_context(cfg)
                wants_recording = ctx.is_game
                game_name = ctx.game_name if ctx.is_game else ""

            if replay.is_running() and time.monotonic() - last_recorder_start >= 30.0:
                failures = 0  # it has proven stable
            if was_running and not replay.is_running():
                # The recorder died on its own. If it barely lived, back off instead of flapping.
                if time.monotonic() - last_recorder_start < 30.0:
                    failures += 1
                    next_attempt = time.monotonic() + min(60.0, 2.0 * 2 ** (failures - 1))
                    recorder_error = read_recorder_log_tail(6, latest_run_only=True) or "gpu-screen-recorder stopped unexpectedly"
                print("[clipz] Recorder stopped unexpectedly.", file=sys.stderr, flush=True)
                replay.stop()
            was_running = replay.is_running()

            if wants_recording and not replay.is_running():
                if time.monotonic() >= next_attempt:
                    try:
                        pid = replay.start()
                    except RuntimeError as exc:
                        failures += 1
                        recorder_error = str(exc)
                        next_attempt = time.monotonic() + min(60.0, 2.0 * 2 ** (failures - 1))
                        print(f"[clipz] Replay buffer failed to start: {exc}", file=sys.stderr, flush=True)
                    else:
                        recorder_error = ""
                        last_recorder_start = time.monotonic()
                        was_running = True
                        reason = f"game detected ({game_name})" if only_when_gaming else "started"
                        print(f"[clipz] Replay buffer {reason} (PID {pid})", flush=True)
            elif not wants_recording:
                recorder_error = ""
                failures = 0
                if replay.is_running():
                    replay.stop()
                    was_running = False
                    print("[clipz] No game active → replay paused to save resources", flush=True)

            _publish()
            if stop_requested():
                stop_event.set()
            stop_event.wait(1.0)
    finally:
        if control is not None:
            control.stop()
            for worker in list(getattr(control, "workers", [])):
                worker.join(timeout=30)  # never cut a clip off while it is being named and indexed
        autoclip.stop()
        replay.stop()
        if ui_server:
            ui_server.shutdown()
            ui_server.server_close()
        lock.release()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clipz",
        description="Clipz — Ultra-lightweight local clipping software for CachyOS (zero social).",
    )
    p.add_argument("--version", action="version", version=f"clipz {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("app", help="Launch the native Qt6 desktop app")
    a.add_argument("--background", action="store_true", help="Start hidden in the system tray")

    d = sub.add_parser("daemon", help="Run the background replay buffer + auto-clipper daemon")
    d.add_argument("--no-ui", action="store_true", help="Run headless without starting the local 127.0.0.1 UI")

    s = sub.add_parser("save", help="Save an instant replay clip now")
    s.add_argument("--seconds", type=int, default=None, help="Save last N seconds (10, 30, 60, 300, 600)")
    s.add_argument("--label", default="Manual", help="Custom trigger label for auto-naming")

    sub.add_parser("record-toggle", help="Start or stop continuous full-session recording")
    sub.add_parser("screenshot", help="Take an instant GPU screenshot (auto-named by active game)")

    b = sub.add_parser("bookmark", help="Drop a timestamped highlight bookmark for the current game")
    b.add_argument("label", nargs="?", default="Highlight", help="Bookmark label")

    u = sub.add_parser("ui", help="Start the local 127.0.0.1 clip library & editor UI")
    u.add_argument("--open", action="store_true", help="Open in default browser automatically")

    ls = sub.add_parser("list", help="List saved clips in your local library")
    ls.add_argument("--game", default=None, help="Filter by game name")
    ls.add_argument("--favorites", action="store_true", help="Only show favorited clips")

    tr = sub.add_parser("trim", help="Trim a clip (fast stream-copy by default)")
    tr.add_argument("file", type=Path, help="Input clip path")
    tr.add_argument("--start", type=float, required=True, help="Start time in seconds")
    tr.add_argument("--end", type=float, required=True, help="End time in seconds")
    tr.add_argument("--accurate", action="store_true", help="Frame-accurate re-encode instead of stream copy")
    tr.add_argument("-o", "--output", type=Path, default=None, help="Output file path")

    cp = sub.add_parser("compress", help="Compress a clip to fit under a target MB (e.g. Discord 10/25/50 MB)")
    cp.add_argument("file", type=Path, help="Input clip path")
    cp.add_argument("--target-mb", type=float, default=10.0, help="Target max file size in MB (default: 10)")
    cp.add_argument("--max-height", type=int, default=720, help="Max video height (default: 720, 0 = original)")
    cp.add_argument("-o", "--output", type=Path, default=None, help="Output file path")

    au = sub.add_parser("audio", help="Mute mic track, mix tracks, mute all, or extract MP3")
    au.add_argument("file", type=Path, help="Input clip path")
    au.add_argument("--mode", choices=["mute-mic", "mix", "mute-all", "extract-mp3"], required=True)
    au.add_argument("-o", "--output", type=Path, default=None, help="Output file path")

    gf = sub.add_parser("gif", help="Export a crisp palette-optimized GIF from a clip")
    gf.add_argument("file", type=Path, help="Input clip path")
    gf.add_argument("--start", type=float, default=0.0)
    gf.add_argument("--end", type=float, default=5.0)
    gf.add_argument("--fps", type=int, default=15)
    gf.add_argument("--width", type=int, default=640)
    gf.add_argument("-o", "--output", type=Path, default=None)

    cl = sub.add_parser("cleanup", help="Enforce max_storage_gb quota (protects favorited clips)")
    cl.add_argument("--dry-run", action="store_true", help="Preview clips that would be removed")

    sub.add_parser("doctor", help="Check CachyOS dependencies, compositor, and print hotkey setup")
    sub.add_parser("config-path", help="Print path to active config.toml")

    gm = sub.add_parser("games", help="Detect supported games (CS2, Dota 2) and set up their auto-clip config files")
    gm.add_argument("--install", action="store_true", help="Create or repair the config of every detected game")

    gsi = sub.add_parser("cs2-gsi-install", help="Install CS2 Game State Integration config for auto-clipping")
    gsi.add_argument(
        "--csgo-cfg-dir",
        type=Path,
        default=None,
        help="Path to CS2 cfg directory (default: auto-detected from your Steam libraries)",
    )

    hk = sub.add_parser("hook", help="Internal post-save hook invoked by gpu-screen-recorder -sc")
    hk.add_argument("filepath", type=Path)
    hk.add_argument("clip_type", nargs="?", default="replay")

    return p


def main(argv: list[str] | None = None) -> int:
    from . import sysinfo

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
            print("Error: Clipz daemon is not running. Start it with: clipz daemon", file=sys.stderr)
            return 1
        print(f"Saved replay clip (label={args.label})")
        return 0
    if args.command == "record-toggle":
        if not toggle_regular_recording():
            print("Error: Clipz daemon is not running.", file=sys.stderr)
            return 1
        print("Toggled regular recording")
        return 0
    if args.command == "screenshot":
        out = take_screenshot(cfg)
        print(out)
        return 0
    if args.command == "bookmark":
        ctx = detect_active_context(cfg)
        db = ClipDatabase()
        bid = db.add_bookmark(ctx.game_name, args.label)
        notify("Bookmark Dropped", f"{ctx.game_name}: {args.label}", enabled=bool(cfg["general"]["notify"]))
        print(f"Bookmark #{bid} saved for {ctx.game_name}: {args.label}")
        return 0
    if args.command == "ui":
        host = str(cfg["general"]["ui_host"])
        port = int(cfg["general"]["ui_port"])
        server = create_ui_server(host, port)
        url = f"http://{host}:{port}"
        print(f"Clipz Local UI running at {url} (Ctrl+C to stop)")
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
        verb = "Would prune" if args.dry_run else "Pruned"
        print(f"{verb} {len(removed)} old non-favorited clip(s).")
        return 0
    if args.command == "games":
        from . import integrations

        if args.install:
            for status, path in integrations.ensure_all(cfg):
                print(f"Set up {status.name}: {path}")
        for status in integrations.detect(cfg):
            where = f"  {status.install_path}" if status.install_path else ""
            print(f"{status.name:<20} {integrations.STATE_LABELS[status.state]:<14}{where}")
            if status.found and status.state != "installed":
                print(f"{'':<20} run: clipz games --install")
            elif status.found and status.integration.note:
                print(f"{'':<20} note: {status.integration.note}")
        return 0
    if args.command == "cs2-gsi-install":
        if args.csgo_cfg_dir is not None:
            target_dir: Path = args.csgo_cfg_dir.expanduser()
        else:
            target_dir = find_cs2_cfg_dir() or expand_path(str(cfg["autoclip"]["cs2_gsi_config_dir"]))
        cfg_file = install_cs2_gsi_config(
            target_dir, str(cfg["autoclip"]["gsi_host"]), int(cfg["autoclip"]["gsi_port"])
        )
        print(f"Installed CS2 GSI config to {cfg_file}")
        return 0
    if args.command == "hook":
        res = handle_post_save_hook(args.filepath, args.clip_type, cfg)
        print(res["filepath"])
        return 0

    return 1
