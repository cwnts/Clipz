"""Small runtime bridge for auto-clip events shown by the desktop game overlay."""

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
