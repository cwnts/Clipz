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
from .autoclip import AutoClipEngine, generate_cs2_gsi_config
from .config import config_path, load_config
from .db import ClipDatabase
from .detector import detect_active_context
from .doctor import run_doctor
from .overlay import write_auto_clip_event
from .recorder import (
    ReplayDaemon,
    handle_post_save_hook,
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


def _cmd_daemon(cfg: dict[str, Any], with_ui: bool) -> int:
    daemon = ReplayDaemon(cfg)
    stop_event = threading.Event()

    def _on_auto_trigger(game: str, label: str) -> None:
        if not trigger_save_clip(trigger=label, game_override=game or None):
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

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    only_when_gaming = bool(cfg.get("recorder", {}).get("only_record_when_gaming", False))
    poll_sec = max(1.0, float(cfg.get("recorder", {}).get("game_poll_interval_sec", 3.0)))

    try:
        autoclip.start()
        if with_ui:
            host = str(cfg["general"]["ui_host"])
            port = int(cfg["general"]["ui_port"])
            ui_server = create_ui_server(host, port)
            threading.Thread(target=ui_server.serve_forever, daemon=True, name="clipz-ui").start()
            print(f"[clipz] Local UI running at http://{host}:{port}", flush=True)

        if not only_when_gaming:
            pid = daemon.start()
            print(f"[clipz] Replay buffer started (PID {pid})", flush=True)

        while not stop_event.is_set():
            if only_when_gaming:
                ctx = detect_active_context(cfg)
                if ctx.is_game and not daemon.is_running():
                    pid = daemon.start()
                    print(f"[clipz] Game detected ({ctx.game_name}) → replay started (PID {pid})", flush=True)
                elif not ctx.is_game and daemon.is_running():
                    daemon.stop()
                    print("[clipz] No game active → replay paused to save resources", flush=True)
            elif not daemon.is_running():
                # Restart recorder if it exited unexpectedly
                time.sleep(1.5)
                if not stop_event.is_set():
                    pid = daemon.start()
                    print(f"[clipz] Replay buffer restarted (PID {pid})", flush=True)
            stop_event.wait(poll_sec)
    finally:
        autoclip.stop()
        daemon.stop()
        if ui_server:
            ui_server.shutdown()
            ui_server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clipz",
        description="Clipz — Ultra-lightweight local clipping software for CachyOS (zero social).",
    )
    p.add_argument("--version", action="version", version=f"clipz {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("app", help="Launch the native Qt6 KDE Plasma desktop app")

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

    gsi = sub.add_parser("cs2-gsi-install", help="Install CS2 Game State Integration config for auto-clipping")
    gsi.add_argument(
        "--csgo-cfg-dir",
        type=Path,
        default=Path.home() / ".local/share/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo/cfg",
        help="Path to CS2 cfg directory",
    )

    hk = sub.add_parser("hook", help="Internal post-save hook invoked by gpu-screen-recorder -sc")
    hk.add_argument("filepath", type=Path)
    hk.add_argument("clip_type", nargs="?", default="replay")

    return p


def main(argv: list[str] | None = None) -> int:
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
        return launch_desktop_app()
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
    if args.command == "cs2-gsi-install":
        target_dir: Path = args.csgo_cfg_dir.expanduser()
        target_dir.mkdir(parents=True, exist_ok=True)
        cfg_file = target_dir / "gamestate_integration_clipz.cfg"
        cfg_file.write_text(
            generate_cs2_gsi_config(str(cfg["autoclip"]["gsi_host"]), int(cfg["autoclip"]["gsi_port"])),
            encoding="utf-8",
        )
        print(f"Installed CS2 GSI config to {cfg_file}")
        return 0
    if args.command == "hook":
        res = handle_post_save_hook(args.filepath, args.clip_type, cfg)
        print(res["filepath"])
        return 0

    return 1
