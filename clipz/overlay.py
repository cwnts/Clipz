"""What the recorder and the overlay tell each other: auto-clips to announce, and clips to save from the overlay."""

from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any

from .config import runtime_dir


def _event_path() -> Path:
    directory = runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "overlay_event.json"


def write_auto_clip_event(game: str, label: str) -> None:
    """Atomically publish the latest auto-clip event for the desktop overlay."""
    path = _event_path()
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        temporary.write_text(
            json.dumps({"timestamp": time.time(), "game": game, "label": label}),
            encoding="utf-8",
        )
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def read_auto_clip_event() -> dict[str, Any] | None:
    """Read the latest auto-clip event, if one has been published."""
    path = _event_path()
    if not path.is_file():
        return None
    try:
        event = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"Invalid auto-clip event file: {path}") from exc
    timestamp = event.get("timestamp") if isinstance(event, dict) else None
    try:
        finite_timestamp = math.isfinite(timestamp) if isinstance(timestamp, (int, float)) else False
    except OverflowError:
        finite_timestamp = False
    if (
        not isinstance(timestamp, (int, float))
        or isinstance(timestamp, bool)
        or not finite_timestamp
    ):
        raise ValueError(f"Invalid auto-clip event data: {path}")
    return event


def save_from_overlay(seconds: int | None, opened_at: float | None, *, game: str = "") -> bool:
    """Save a clip that ends when the overlay was opened, so it shows the play and not the overlay on top of it.

    `seconds` is the length, None for everything the replay buffer holds. `game` names the clip when the caller knows
    better than the active window, which is the overlay itself right now. False when nothing is being recorded.
    """
    from .config import load_config
    from .recorder import trigger_save_clip

    buffer = float(load_config()["recorder"].get("replay_seconds", 60))
    covered = max(0.0, time.time() - opened_at) if opened_at else 0.0
    if covered < 0.5 or covered > buffer - 2.0:  # just opened, or nothing from before is left
        return trigger_save_clip(seconds=seconds, game_override=game or None)
    tail = covered + 0.15  # not one picture of the overlay
    return trigger_save_clip(lookback=tail + (seconds or buffer), tail=tail, game_override=game or None)
