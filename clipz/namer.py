"""Auto-naming and folder organization for saved clips."""

from __future__ import annotations

import datetime as dt
import errno
import re
import shutil
from pathlib import Path
from typing import Any

from .config import expand_path

_UNSAFE_CHARS_RE = re.compile(r'[^A-Za-z0-9._ -]+')
_MULTI_UNDERSCORE_RE = re.compile(r"_+")


def sanitize_segment(text: str, max_len: int = 64, fallback: str = "Clip") -> str:
    """Convert any game or event title into a clean, cross-filesystem-safe segment."""
    cleaned = _UNSAFE_CHARS_RE.sub("", text or "").strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned).strip("._-")
    if not cleaned:
        return fallback
    return cleaned[:max_len].rstrip("._-") or fallback


def build_clip_path(
    cfg: dict[str, Any],
    *,
    game_name: str,
    trigger: str = "Manual",
    ext: str = "mp4",
    timestamp: dt.datetime | None = None,
) -> Path:
    """Compute the final organized destination path without overwriting existing files."""
    general = cfg.get("general", {})
    naming = cfg.get("naming", {})

    now = timestamp or dt.datetime.now()
    date_str = now.strftime(str(naming.get("date_format", "%Y-%m-%d")))
    time_str = now.strftime(str(naming.get("time_format", "%H-%M-%S")))

    safe_game = sanitize_segment(game_name, max_len=48, fallback=str(naming.get("fallback_game_name", "Desktop")))
    safe_trigger = sanitize_segment(trigger, max_len=32, fallback="Manual")

    clips_root = expand_path(str(general.get("clips_dir", "~/Videos/Clipz")))
    target_dir = clips_root / safe_game if general.get("organize_by_game", True) else clips_root
    target_dir.mkdir(parents=True, exist_ok=True)

    template = str(general.get("filename_template", "{game}_{trigger}_{date}_{time}"))
    try:
        stem = template.format(
            game=safe_game,
            trigger=safe_trigger,
            date=date_str,
            time=time_str,
        )
    except (KeyError, ValueError):
        stem = f"{safe_game}_{safe_trigger}_{date_str}_{time_str}"

    stem = sanitize_segment(stem, max_len=140, fallback=f"Clip_{date_str}_{time_str}")
    clean_ext = ext.lstrip(".").lower() or "mp4"

    candidate = target_dir / f"{stem}.{clean_ext}"
    counter = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = target_dir / f"{stem}_{counter}.{clean_ext}"
        counter += 1
    return candidate


def move_and_name_clip(
    source_file: Path,
    cfg: dict[str, Any],
    *,
    game_name: str,
    trigger: str = "Manual",
    timestamp: dt.datetime | None = None,
) -> Path:
    """Atomically move (or cross-device copy+unlink) a staged clip into its final auto-named path."""
    if not source_file.is_file():
        raise FileNotFoundError(f"Source clip not found: {source_file}")
    ext = source_file.suffix.lstrip(".") or "mp4"
    while True:
        dest = build_clip_path(cfg, game_name=game_name, trigger=trigger, ext=ext, timestamp=timestamp)
        try:
            dest.touch(exist_ok=False)
            break
        except FileExistsError:
            continue
    try:
        try:
            source_file.replace(dest)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.copy2(source_file, dest)
            source_file.unlink()
    except OSError:
        dest.unlink(missing_ok=True)
        raise
    return dest
