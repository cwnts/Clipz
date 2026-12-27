"""Try out a finished Clipz build from the outside, the way somebody's computer would run it.

    python packaging/smoke_test.py --app <program> --cli <program> --tools <folder with its ffmpeg>

Everything happens in temporary folders, never in your own library. It stops with an error when the command line,
the bundled ffmpeg, the recorder or any page of the window doesn't work.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BOX = Path(tempfile.mkdtemp(prefix="clipz-smoke-"))
os.environ.update({f"XDG_{name}": str(BOX / folder) for name, folder in {
    "CONFIG_HOME": "config", "DATA_HOME": "data", "CACHE_HOME": "cache", "RUNTIME_DIR": "run",
}.items()})  # fmt: skip
(BOX / "run").mkdir(mode=0o700)
if sys.platform.startswith("linux"):
    os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)  # stay away from the desktop this may be running on

import clipz  # noqa: E402
from clipz import config, daemon  # noqa: E402


def step(title: str) -> None:
    print(f"\n==> {title}", flush=True)


def run(*command: Any, timeout: float = 180, **options: Any) -> str:
    started = time.monotonic()
    result = subprocess.run(
        [str(part) for part in command], capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, stdin=subprocess.DEVNULL, **options,
    )  # fmt: skip
    output = (result.stdout + result.stderr).strip()
    if output:
        print("    " + output.replace("\n", "\n    "), flush=True)
    if result.returncode:
        raise SystemExit(f"failed with exit code {result.returncode}: {' '.join(map(str, command))}")
    print(f"    ({time.monotonic() - started:.1f} s)", flush=True)
    return output


def tail(file: Path, lines: int = 25) -> None:
    if file.is_file():
        print(f"    --- {file.name}")
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]:
            print("    " + line[:300])


def configure(**recorder: Any) -> None:
    cfg = config.load_config()
    cfg["general"].update(
        clips_dir=str(BOX / "clips"), staging_dir=str(BOX / "staging"), autostart_replay=False, notify=False
    )
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]  # CS2 and Dota 2 are listened to as usual, but not where a real Clipz would
    cfg["autoclip"].update(gsi_port=port, auto_install_game_configs=False, log_watchers=[])
    cfg["recorder"].update(config.DEFAULT_CONFIG["recorder"], **recorder)
    config.save_config(cfg)


def record(cli: str, label: str, *, seconds: float) -> bool:
    """Run the background recorder for a moment and save a clip with it. False when there was nothing to record."""
    process = subprocess.Popen([cli, "daemon", "--no-ui"], stdin=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 45
        recorder: dict[str, Any] = {}
        while time.monotonic() < deadline and process.poll() is None:
            recorder = (daemon.read_status() or {}).get("recorder", {})
            if recorder.get("state") in {"recording", "error", "failed"}:
                break
            time.sleep(0.5)
        print("    recorder:", recorder, flush=True)
        print("    games:", (daemon.read_status() or {}).get("autoclip", {}).get("gsi"), flush=True)
        if recorder.get("state") != "recording":
            return False
        time.sleep(seconds)
        run(cli, "save", "--label", label, "--seconds", 3)
        deadline = time.monotonic() + 30
        clips: list[Path] = []
        while time.monotonic() < deadline and not clips:
            clips = list((BOX / "clips").rglob(f"*{label}*.mp4"))
            time.sleep(0.5)
        print("    saved:", *(f"{clip.name} ({clip.stat().st_size} bytes)" for clip in clips), flush=True)
        return bool(clips)
    finally:
        daemon.stop_daemon(timeout=20)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()


def open_window(app: str, pictures: Path) -> bool:
    """Let the app go through all its pages and take pictures of them. False when it found a problem."""
    talk = {"QT_FORCE_STDERR_LOGGING": "1", "QT_LOGGING_RULES": "qt.multimedia.ffmpeg.hwaccel.debug=true"}
    env = {**os.environ, **talk}
    command, logs = [app], [BOX / "window.out", BOX / "window.err"]
    bundle = next((folder for folder in Path(app).parents if folder.suffix == ".app"), None)
    if bundle:  # Like a double click in the Finder. Started any other way, macOS takes it for a part of this script.
        command = ["open", "-n", "-W", "--stdout", str(logs[0]), "--stderr", str(logs[1])]
        for name, value in env.items():
            if name.startswith(("XDG_", "QT_")):
                command += ["--env", f"{name}={value}"]
        command += [str(bundle), "--args"]
    with logs[0].open("w") as out, logs[1].open("w") as err:
        result = subprocess.run(
            [*command, "--smoke-test", str(pictures)], timeout=150, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env
        )
    said = "\n".join(log.read_text(encoding="utf-8", errors="replace") for log in reversed(logs))
    streams = re.compile(r"\s+(Metadata:|Duration:|Stream #|Side data|Chapters?:|[\w-]+ *: )")  # ffmpeg's list for every clip
    for line in said.splitlines():
        if line.strip() and not streams.match(line):
            print("    " + line[:300])
    print(f"    exit code {result.returncode}")
    # `open` doesn't pass the app's exit code on, and the windowed Windows program has no output, only a log file.
    return result.returncode == 0 and (not bundle or ", 0 problems," in said)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--app", required=True, help="the program that opens the window")
    parser.add_argument("--cli", required=True, help="the command line program (may be the same file)")
    parser.add_argument("--tools", type=Path, help="folder with the build's own ffmpeg, to make demo clips with")
    parser.add_argument("--pictures", type=Path, default=BOX / "pictures", help="where to put the window's pictures")
    parser.add_argument("--print-pictures", action="store_true", help="also print them as base64 text")
    parser.add_argument("--screen", action="store_true", help="also try to record the real screen (never fails)")
    args = parser.parse_args()
    app, cli = shutil.which(args.app) or args.app, shutil.which(args.cli) or args.cli

    step("Command line")
    version = run(cli, "--version")
    if version.split() != ["clipz", clipz.__version__]:
        raise SystemExit(f"expected version {clipz.__version__}")
    configure()
    run(cli, "doctor")

    step("Demo library")
    path = os.environ.get("PATH", "")
    if args.tools:
        path = str(args.tools.resolve()) + os.pathsep + path
    run(sys.executable, ROOT / "packaging" / "demo_library.py", BOX / "clips", env={**os.environ, "PATH": path})
    listed = run(cli, "list")

    step("Clip tools with the ffmpeg the build finds by itself")
    clip = next((BOX / "clips").rglob("*Ace*.mp4"))
    made = [BOX / name for name in ("trim.mp4", "small.mp4", "sound.mp3", "moment.gif")]
    run(cli, "trim", clip, "--start", 1, "--end", 3, "--exact", "-o", made[0])
    run(cli, "compress", clip, "--target-mb", 1, "-o", made[1])
    run(cli, "audio", clip, "--mode", "extract-mp3", "-o", made[2])
    run(cli, "gif", clip, "--start", 0, "--end", 2, "-o", made[3])
    missing = [file.name for file in made if not file.is_file() or file.stat().st_size < 1000]
    if missing or "Counter-Strike 2" not in listed:
        raise SystemExit(f"missing results: {missing or 'demo clips in the list'}")

    step("Recorder, with a test picture instead of the screen")
    configure(
        backend="ffmpeg", replay_seconds=6, fps=30, audio_tracks=[], ffmpeg_encoder="libx264",
        ffmpeg_input="-re -f lavfi -i testsrc=size=320x180:rate=30",
    )  # fmt: skip
    recorded = record(cli, "SmokeTest", seconds=6)
    if not recorded:
        tail(config.cache_dir() / "recorder.log")
        raise SystemExit("the recorder didn't save a clip")

    if args.screen:
        step("Recorder, with the real screen (for information)")
        configure()
        print("    result:", "recorded" if record(cli, "RealScreen", seconds=6) else "not possible on this machine")
        tail(config.cache_dir() / "recorder.log")

    step("Every page of the window")
    configure()
    fine = open_window(app, args.pictures)
    tail(config.cache_dir() / "clipz.log", 40)  # where the windowed Windows program writes
    pictures = sorted(args.pictures.glob("*.jpg"))
    print("    pictures:", *(f"{file.name} ({file.stat().st_size} bytes)" for file in pictures))
    if not fine or len(pictures) < 6:
        raise SystemExit(f"the window check failed ({len(pictures)} pictures)")

    if args.print_pictures:
        for file in pictures:
            print(f"-----BEGIN PICTURE {sys.platform}-{file.name}-----")
            print(base64.encodebytes(file.read_bytes()).decode().strip())
            print(f"-----END PICTURE {sys.platform}-{file.name}-----", flush=True)
    step("All good")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(BOX, ignore_errors=True)
