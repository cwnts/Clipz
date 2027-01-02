"""Turns raw daemon / auto-clip state into short, honest status text for the desktop app."""

from __future__ import annotations

import time
from typing import Any

from ..catalog import event_title
from ..config import recorded_fps
from ..games_live import in_words, profile_of, settings_for

# kind: ok | warn | error | off  (drives the dot / card accent colour)
Status = tuple[str, str, str]  # (headline, detail, kind)


def _count(number: int, unit: str) -> str:
    plural = "es" if unit.endswith("ch") else "s"
    return f"{number} {unit}{'' if number == 1 else plural}"


def format_ago(timestamp: float, now: float | None = None) -> str:
    seconds = max(0.0, (now if now is not None else time.time()) - float(timestamp or 0.0))
    if seconds < 10:
        return "just now"
    if seconds < 60:
        return f"{_count(int(seconds), 'second')} ago"
    if seconds < 3600:
        return f"{_count(int(seconds // 60), 'minute')} ago"
    if seconds < 86400:
        return f"{_count(int(seconds // 3600), 'hour')} ago"
    return f"{_count(int(seconds // 86400), 'day')} ago"


def format_span(seconds: float) -> str:
    """A buffer length in words: "60 seconds", "2 minutes", "90 seconds"."""
    total = max(0, int(seconds))
    if total >= 120 and total % 60 == 0:
        return _count(total // 60, "minute")
    return _count(total, "second")


def format_duration(seconds: float) -> str:
    total = max(0, int(round(float(seconds or 0.0))))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_bytes(num: int | float) -> str:
    value = float(num or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} GB"


def describe_gpu(status: dict[str, Any] | None) -> str:
    """The graphics card and whether it is being spared, as far as the recorder tells: "GPU Eco mode, NVIDIA RTX 4070"."""
    eco = ((status or {}).get("recorder") or {}).get("eco_mode")
    gpu = (status or {}).get("gpu") or ""
    if isinstance(gpu, dict):
        gpu = gpu.get("name") or gpu.get("encoder") or ""
    return ", ".join(part for part in ("GPU Eco mode" if eco in (True, "eco") else "", str(gpu)) if part)


def describe_recorder(status: dict[str, Any] | None, cfg: dict[str, Any], *, starting: bool = False) -> Status:
    """What the replay buffer is doing, for the recorder strip and its status panel."""
    rec = cfg.get("recorder", {})
    seconds = int((status or {}).get("recorder", {}).get("replay_seconds") or rec.get("replay_seconds", 60))
    if status is None:
        if starting:
            return "Starting", "Getting the recorder ready.", "warn"
        return "Off", f"Turn it on to keep the last {format_span(seconds)} of your game ready to save.", "off"
    recorder = status.get("recorder", {})
    state = str(recorder.get("state") or "starting")
    if status.get("stale"):
        return "Not responding", "The background recorder stopped answering. Turn it off and on again.", "error"
    if state == "recording":
        gpu = describe_gpu(status)
        detail = f"Keeping the last {format_span(seconds)}, {recorded_fps(rec)} frames per second."
        return "Ready", f"{detail} {gpu}." if gpu else detail, "ok"
    if state == "waiting_for_game":
        return "Waiting for a game", "Recording starts by itself when you launch one.", "warn"
    if state == "error":
        first = str(recorder.get("error") or "The recorder failed to start").strip().splitlines()
        return "Recorder error", (first[-1] if first else "The recorder failed to start")[:140], "error"
    return "Starting", "Getting the recorder ready.", "warn"


def describe_eco(only_gaming: bool) -> Status:
    """Whether the recorder rests while no game runs."""
    if only_gaming:
        return "On", "Nothing is recorded on the desktop, so the graphics card rests until you play.", "ok"
    return "Off", "Always recording, also on the desktop.", "off"


def playing(status: dict[str, Any] | None) -> str:
    """The game that is being played right now, or ''."""
    return str(((status or {}).get("game") or {}).get("name") or "")


def describe_autoclip(status: dict[str, Any] | None, cfg: dict[str, Any]) -> Status:
    """Whether plays are being caught, and what that is waiting for."""
    if not cfg.get("autoclip", {}).get("enabled", True):
        return "Off", "Turn on auto-clipping in Settings to catch your plays by themselves.", "off"
    if status is None:
        return "Paused", "Runs together with the replay buffer.", "off"

    engine = status.get("autoclip") or {}
    problems = [str(part["error"]) for part in (engine.get("gsi") or {}, engine.get("audio") or {}) if part.get("enabled") and part.get("error")]
    source = engine.get("source") or {}
    if source.get("problem"):
        problems.insert(0, str(source["problem"]))
    if problems:
        return "Needs attention", problems[0][:140], "error"

    last = engine.get("last_event")
    recap = ""
    if last:
        ago = format_ago(float(last.get("timestamp", 0.0)))
        recap = f"Last one: {event_title(str(last.get('label') or 'Highlight')).lower()}, {ago}."
    game = playing(status)
    if not game:
        return "On", recap or "Starts by itself with your next game.", "ok"
    settings, profile = settings_for(cfg, game), profile_of(game)
    if not settings.enabled:
        return f"Off in {game}", "You can turn it on for this game in Settings.", "off"
    if not settings.catches_anything():
        return f"Nothing chosen for {game}", "Tell Clipz in Settings what counts as a play in this game.", "warn"
    if profile is not None and source and not source.get("heard_at") and not engine.get("cues"):
        return f"Waiting for {game}", (profile.setup or "The game reports your plays once a match has started.")[:140], "warn"
    return f"On in {game}", recap or f"Catching {_lower(in_words(settings))}.", "ok"


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def describe_hotkeys(enabled: bool, summary: str, states: dict[str, Any]) -> Status:
    """Whether the hotkeys reach Clipz from inside a game."""
    if not enabled:
        return "Only in Clipz", "Turn on system-wide hotkeys so they also work inside your games.", "off"
    bad = [s for s in states.values() if getattr(s, "status", "") in {"error", "conflict"}]
    active = [s for s in states.values() if getattr(s, "status", "") in {"active", "pending"}]
    if bad and not active:
        return "Unavailable", str(getattr(bad[0], "detail", "") or summary)[:140], "error"
    if bad:
        return "Partly working", f"{len(active)} work in games, {len(bad)} need attention. See Hotkeys in Settings.", "warn"
    if not active:
        return "None set", "Choose your keys under Hotkeys in Settings.", "off"
    return "Work in games", f"{_count(len(active), 'hotkey')} registered with your system.", "ok"


def describe_sound(status: dict[str, Any] | None, cfg: dict[str, Any]) -> Status:
    """Which sounds end up in a clip."""
    names = {"default_output": "game sound", "default_input": "your microphone"}
    recorder = (status or {}).get("recorder") or {}
    recording = recorder.get("state") == "recording"
    wanted = cfg.get("recorder", {}).get("audio_tracks", [])
    tracks = recorder.get("sound", wanted) if recording else wanted
    heard = list(dict.fromkeys(names.get(str(track), "another source") for track in tracks))
    if not heard and wanted:
        return "No sound", str(recorder.get("warning") or "No sound device was found. Choose one under Recording in Settings.")[:140], "warn"
    if not heard:
        return "No sound", "Clips are silent. Turn on a sound under Recording in Settings.", "warn"
    detail = f"{' and '.join(heard)}{', on separate tracks' if len(heard) > 1 else ' only'}.".capitalize()
    return ("Recording" if recording else "Ready"), detail, "ok" if recording else "off"


def describe_engine(ffmpeg: str, problem: str) -> Status:
    """Whether everything that records and edits is there. `problem` is why nothing can be recorded, or ''."""
    if not ffmpeg:
        return "Incomplete", "ffmpeg is missing, so clips can't be saved or edited.", "error"
    if problem:
        return "Incomplete", problem, "error"
    return "Complete", "The recorder and the editor have all they need.", "ok"


def live_report(status: dict[str, Any] | None, cfg: dict[str, Any], hotkey_lines: list[str]) -> str:
    """Plain-text snapshot of the background engine, auto-clip sources and hotkeys."""
    lines = ["Background engine", "-" * 17]
    if status is None:
        lines.append("  Not running. Press Turn on at the top of the window to start the replay buffer.")
    else:
        recorder = status.get("recorder", {})
        lines.append(f"  Process {status.get('pid', '?')}, recorder: {recorder.get('state', 'unknown')}")
        if recorder.get("game"):
            lines.append(f"  Detected game: {recorder['game']}")
        if recorder.get("error"):
            lines.append("  Recorder error:")
            lines.extend(f"    {row}" for row in str(recorder["error"]).splitlines()[-6:])
        engine = status.get("autoclip", {})
        lines += ["", "Auto-clip sources", "-" * 17]
        if not engine.get("enabled", True):
            lines.append("  Auto-clipping is switched off in Settings.")
        else:
            gsi = engine.get("gsi", {})
            if gsi.get("enabled"):
                where = f"{gsi.get('host')}:{gsi.get('port')}"
                if gsi.get("listening"):
                    seen = (
                        f"last data {format_ago(float(gsi['last_payload_at']))} ({gsi.get('last_game') or 'game'})"
                        if gsi.get("last_payload_at")
                        else "no game has connected yet"
                    )
                    lines.append(f"  Game events on {where}: {seen}")
                else:
                    lines.append(f"  Game events on {where}: NOT RUNNING ({gsi.get('error') or 'unknown error'})")
            else:
                lines.append("  Game events: switched off")
            for watcher in engine.get("watchers", []):
                found = "found" if watcher.get("exists") else "waiting for the file to appear"
                lines.append(
                    f"  Log watcher “{watcher.get('name')}”: {found}, {_count(int(watcher.get('matches', 0)), 'match')}"
                    + (f" [{watcher['error']}]" if watcher.get("error") else "")
                )
            audio = engine.get("audio", {})
            if audio.get("enabled"):
                state = "listening" if audio.get("running") else f"not running ({audio.get('error') or 'starting'})"
                lines.append(f"  Loud moments: {state}")
            last = engine.get("last_event")
            if last:
                lines.append(
                    f"  Last auto-clip: {last.get('label')} in {last.get('game') or 'a game'}, "
                    f"{format_ago(float(last.get('timestamp', 0.0)))} ({engine.get('events', 0)} in total)"
                )
            else:
                lines.append("  Nothing has been clipped automatically yet this session.")
    lines += ["", "Hotkeys", "-" * 7]
    lines.extend(f"  {row}" for row in (hotkey_lines or ["No hotkey information yet."]))
    return "\n".join(lines)
