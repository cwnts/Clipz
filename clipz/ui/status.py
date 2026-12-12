"""Turns raw daemon / auto-clip state into short, honest status text for the desktop app."""

from __future__ import annotations

import time
from typing import Any

# kind: ok | warn | error | off  (drives the dot / card accent colour)
Status = tuple[str, str, str]  # (headline, detail, kind)


def format_ago(timestamp: float, now: float | None = None) -> str:
    seconds = max(0.0, (now if now is not None else time.time()) - float(timestamp or 0.0))
    if seconds < 10:
        return "just now"
    if seconds < 60:
        return f"{int(seconds)}s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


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


def describe_recorder(status: dict[str, Any] | None, cfg: dict[str, Any], *, starting: bool = False) -> Status:
    """Replay-buffer headline for the sidebar and overview card."""
    rec = cfg.get("recorder", {})
    seconds = int((status or {}).get("recorder", {}).get("replay_seconds") or rec.get("replay_seconds", 60))
    profile = f"{rec.get('fps', 60)} fps · {rec.get('codec', 'h264')}"
    if status is None:
        if starting:
            return "Starting…", "Launching the replay buffer", "warn"
        return "Stopped", "Start the replay buffer to capture clips", "off"
    recorder = status.get("recorder", {})
    state = str(recorder.get("state") or "starting")
    if status.get("stale"):
        return "Not responding", "The background engine stopped reporting", "error"
    if state == "recording":
        return "Recording", f"Keeping the last {seconds}s · {profile}", "ok"
    if state == "waiting_for_game":
        return "Waiting for a game", "Starts automatically when a game launches", "warn"
    if state == "error":
        first = str(recorder.get("error") or "Recorder failed to start").strip().splitlines()
        return "Recorder error", (first[-1] if first else "Recorder failed to start")[:110], "error"
    return "Starting…", "Launching the replay buffer", "warn"


def describe_autoclip(status: dict[str, Any] | None, cfg: dict[str, Any]) -> Status:
    """Auto-clip headline that says exactly which sources are live and what they are waiting for."""
    ac = cfg.get("autoclip", {})
    if not ac.get("enabled", True):
        return "Off", "Turn it on in Settings → Auto-clip", "off"
    if status is None:
        return "Idle", "Runs together with the replay buffer", "off"

    engine = status.get("autoclip", {})
    gsi = engine.get("gsi", {})
    live: list[str] = []
    problems: list[str] = []
    waiting = ""

    if gsi.get("enabled"):
        if gsi.get("listening"):
            live.append("CS2 / Dota 2")
            if not gsi.get("last_payload_at"):
                waiting = "Waiting for CS2 or Dota 2 data. Install the CS2 config in Settings if you play it."
        elif gsi.get("error"):
            problems.append(str(gsi["error"]))
    for watcher in engine.get("watchers", []):
        live.append(str(watcher.get("name") or "Game log"))
    audio = engine.get("audio", {})
    if audio.get("enabled"):
        if audio.get("running"):
            live.append("Audio spikes")
        elif audio.get("error"):
            problems.append(str(audio["error"]))

    last = engine.get("last_event")
    if last:
        game = f" · {last['game']}" if last.get("game") else ""
        ago = format_ago(float(last.get("timestamp", 0.0)))
        recap = f"Last: {last.get('label', 'Highlight')}{game} · {ago}"
    else:
        recap = ""

    if problems:
        return "Needs attention", problems[0][:110], "error"
    if not live:
        return "No active source", "Enable game-state, a log watcher, or audio spikes in Settings", "warn"
    detail = recap or waiting or "Listening: " + ", ".join(live)
    return "Listening", detail[:120], "ok"


def describe_hotkeys(enabled: bool, summary: str, states: dict[str, Any]) -> Status:
    """Hotkey card text from the GlobalHotkeys facade state."""
    if not enabled:
        return "In-app only", "Enable system-wide hotkeys in Settings → Shortcuts", "off"
    bad = [s for s in states.values() if getattr(s, "status", "") in {"error", "conflict"}]
    active = [s for s in states.values() if getattr(s, "status", "") in {"active", "pending"}]
    if bad and not active:
        return "Unavailable", str(getattr(bad[0], "detail", "") or summary)[:110], "error"
    if bad:
        return f"{len(active)} active", f"{len(bad)} need attention. See Settings → Shortcuts", "warn"
    return f"{len(active)} system-wide", summary, "ok" if active else "off"


def live_report(status: dict[str, Any] | None, cfg: dict[str, Any], hotkey_lines: list[str]) -> str:
    """Plain-text snapshot of the background engine, auto-clip sources and hotkeys."""
    lines = ["Background engine", "-" * 17]
    if status is None:
        lines.append("  Not running. Start the replay buffer from the sidebar.")
    else:
        recorder = status.get("recorder", {})
        lines.append(f"  Daemon PID {status.get('pid', '?')}  ·  recorder: {recorder.get('state', 'unknown')}")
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
                    lines.append(f"  Game-state listener on {where}: {seen}")
                else:
                    lines.append(f"  Game-state listener on {where}: NOT RUNNING ({gsi.get('error') or 'unknown error'})")
            else:
                lines.append("  Game-state listener: disabled")
            for watcher in engine.get("watchers", []):
                found = "found" if watcher.get("exists") else "waiting for the file to appear"
                lines.append(
                    f"  Log watcher “{watcher.get('name')}”: {found}, {watcher.get('matches', 0)} match(es)"
                    + (f" [{watcher['error']}]" if watcher.get("error") else "")
                )
            audio = engine.get("audio", {})
            if audio.get("enabled"):
                state = "listening" if audio.get("running") else f"not running ({audio.get('error') or 'starting'})"
                lines.append(f"  Audio spike trigger: {state}")
            last = engine.get("last_event")
            if last:
                lines.append(
                    f"  Last auto-clip: {last.get('label')} · {last.get('game') or 'game'} · "
                    f"{format_ago(float(last.get('timestamp', 0.0)))}  ({engine.get('events', 0)} total)"
                )
            else:
                lines.append("  No auto-clip has fired yet this session.")
    lines += ["", "Hotkeys", "-" * 7]
    lines.extend(f"  {row}" for row in (hotkey_lines or ["No hotkey information yet."]))
    return "\n".join(lines)
