"""Fill an empty Clipz library with generated clips, for release screenshots and smoke tests.

Uses whatever XDG_* folders are set, and refuses to touch a library that already has clips in it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clipz import sysinfo  # noqa: E402
from clipz.config import data_dir  # noqa: E402
from clipz.db import ClipDatabase  # noqa: E402
from clipz.tools import generate_thumbnail, probe_media  # noqa: E402

HOUR = 3600.0
# (game, what happened, how long ago, seconds, moving picture)
CLIPS = [
    ("Counter-Strike 2", "Ace", 1.2 * HOUR, 9, "gradients=c0=0x1b2a41:c1=0xc8553d:c2=0xf2a65a:c3=0x0b132b:n=4:speed=0.03:seed=7"),
    ("Counter-Strike 2", "TripleKill", 1.6 * HOUR, 7, "mandelbrot=maxiter=90:start_x=-0.745:start_y=0.112:start_scale=0.03"),
    ("Counter-Strike 2", "Manual", 2.1 * HOUR, 6, "gradients=c0=0x243b55:c1=0x8d99ae:c2=0xd9c5a0:n=3:speed=0.02:seed=3"),
    ("Counter-Strike 2", "BombDefuse", 27 * HOUR, 6, "gradients=c0=0x0f2027:c1=0x2c5364:c2=0xffb347:n=3:speed=0.04:seed=11"),
    ("Counter-Strike 2", "QuadKill", 28 * HOUR, 8, "mandelbrot=maxiter=70:start_x=-1.25:start_y=0.02:start_scale=0.06"),
    ("Elden Ring", "Manual", 50 * HOUR, 8, "gradients=c0=0x2b2116:c1=0xb08d57:c2=0x5b3a29:c3=0xe6c87d:n=4:speed=0.02:seed=5"),
    ("Elden Ring", "Manual", 51 * HOUR, 5, "gradients=c0=0x1a1a2e:c1=0x533483:c2=0xe94560:n=3:speed=0.03:seed=21"),
    ("Minecraft", "Advancement", 98 * HOUR, 6, "life=size=160x90:mold=10:ratio=0.4:death_color=0x3b7a2a:life_color=0x9ad36a:stitch=1:seed=4,scale=1280:720:flags=neighbor"),
    ("Dota 2", "Rampage", 200 * HOUR, 7, "gradients=c0=0x10002b:c1=0x5a189a:c2=0xff6d00:n=3:speed=0.05:seed=9"),
]  # fmt: skip


def make_clip(dest: Path, seconds: int, source: str) -> None:
    joiner = ":" if "=" in source.split(",")[0] else "="
    first, _, rest = source.partition(",")
    video = f"{first}{joiner}rate=30" + ("" if "size=" in first else ":size=1280x720") + (f",{rest}" if rest else "")
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", video, "-f", "lavfi", "-i", "sine=frequency=220",
         "-f", "lavfi", "-i", "sine=frequency=330", "-t", str(seconds), "-map", "0:v", "-map", "1:a", "-map", "2:a",
         "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(dest)],
        check=True, stdin=subprocess.DEVNULL, **sysinfo.no_window_kwargs(),
    )  # fmt: skip


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: demo_library.py <empty folder for the clips>")
    if not os.environ.get("XDG_DATA_HOME"):
        raise SystemExit("set XDG_DATA_HOME (and the other XDG folders) first, so this never touches your own library")
    sysinfo.setup_bundled_tools()
    db = ClipDatabase()
    if db.list_clips(limit=1):
        raise SystemExit(f"{data_dir()} already has clips in it")
    now = time.time()
    for number, (game, event, age, seconds, source) in enumerate(CLIPS):
        moment = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(now - age))
        folder = game.replace(" ", "_")
        clip = Path(sys.argv[1]) / folder / f"{folder}_{event}_{moment}.mp4"
        make_clip(clip, seconds, source)
        info = probe_media(clip)
        thumb = generate_thumbnail(clip)
        clip_id = db.add_clip(
            clip, game, event, duration_sec=info.duration_sec, size_bytes=info.size_bytes, width=info.width,
            height=info.height, fps=info.fps, audio_tracks=info.audio_tracks, thumbnail_path=str(thumb) if thumb else "",
            created_at=now - age,
        )  # fmt: skip
        if number in (0, 5):
            db.update_clip(clip_id, favorite=True)
    print(f"{len(CLIPS)} demo clips in {sys.argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
