"""Auto-clipping engine: CS2/Dota2 local GSI listener, game log regex watcher, and PipeWire audio spike detector."""

from __future__ import annotations

import json
import math
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from .config import expand_path


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class CooldownGate:
    """Thread-safe cooldown tracker preventing rapid duplicate auto-clips."""

    def __init__(self, cooldown_seconds: float) -> None:
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._last_trigger: float = 0.0
        self._lock = threading.Lock()

    def allow(self, now: float | None = None) -> bool:
        t = now if now is not None else time.monotonic()
        with self._lock:
            if self._last_trigger > 0 and (t - self._last_trigger) < self.cooldown_seconds:
                return False
            self._last_trigger = t
            return True


class CS2GSIAnalyzer:
    """Stateful analyzer for Counter-Strike 2 Game State Integration JSON payloads.

    One highlight per round: kills (and your own bomb defuse) are tracked while the round plays, and a single
    event is produced when the round ends. Its clip window runs from PRE_ROLL seconds before the round's first
    event to POST_ROLL seconds after its last one.
    """

    PRE_ROLL = 5.0
    POST_ROLL = 5.0

    def __init__(self, min_multikill: int = 3, clip_defuse: bool = True) -> None:
        self.min_multikill = max(2, min_multikill)
        self.clip_defuse = clip_defuse
        self._last_round_phase: str = ""
        self._last_bomb_state: str = ""
        self._last_seen_kills = 0
        self._round_done = False  # the current round was already turned into an event (or ignored)
        self._reset_round()

    def _reset_round(self) -> None:
        self._kills = 0
        self._first_kill_at: float | None = None
        self._last_kill_at: float | None = None
        self._defused_at: float | None = None

    def _finish_round(self, game: str, now: float) -> tuple[str, str, float, float] | None:
        qualifies_kills = self._kills >= self.min_multikill and self._first_kill_at is not None
        defused_at = self._defused_at
        first_kill_at, last_kill_at, kills = self._first_kill_at, self._last_kill_at, self._kills
        self._reset_round()
        if not qualifies_kills and defused_at is None:
            return None
        times = [t for t in (first_kill_at, last_kill_at) if qualifies_kills and t is not None]
        if defused_at is not None:
            times.append(defused_at)
        window_start = min(times) - self.PRE_ROLL
        window_end = max(times) + self.POST_ROLL
        if qualifies_kills:
            labels = {2: "DoubleKill", 3: "TripleKill", 4: "QuadKill", 5: "Ace"}
            label = labels.get(kills, f"{kills}K")
        else:
            label = "BombDefuse"
        return game, label, window_start, window_end

    def inspect(
        self, payload: dict[str, Any], now: float | None = None
    ) -> tuple[str, str, float, float] | None:
        """Return (game, label, window_start, window_end) (epoch seconds) when a round with a highlight ends."""
        now = time.time() if now is None else now
        provider = _as_dict(payload.get("provider"))
        app_name = str(provider.get("name") or "Counter-Strike 2")
        player = _as_dict(payload.get("player"))
        state = _as_dict(player.get("state"))
        round_info = _as_dict(payload.get("round"))

        # While dead or spectating, CS2 reports the observed player. Never clip someone else's play.
        provider_id = str(provider.get("steamid") or "")
        player_id = str(player.get("steamid") or "")
        if provider_id and player_id and provider_id != player_id:
            return None

        event: tuple[str, str, float, float] | None = None
        phase = str(round_info.get("phase") or "")
        round_kills = _as_int(state.get("round_kills"))
        new_round = (phase == "freezetime" and self._last_round_phase != "freezetime") or round_kills < self._last_seen_kills
        if new_round:
            if not self._round_done:
                # A new round began without us seeing the previous one end: close it out now.
                event = self._finish_round(app_name, now)
            self._reset_round()
            self._round_done = False
        self._last_seen_kills = round_kills

        if not self._round_done:
            if round_kills > self._kills:
                if self._kills == 0:
                    self._first_kill_at = now
                self._last_kill_at = now
                self._kills = round_kills
            bomb_state = str(round_info.get("bomb") or "")
            if bomb_state == "defused" and self._last_bomb_state != "defused" and self.clip_defuse:
                # Only a defuse CS2 explicitly attributes to you counts, never a teammate's or an enemy's.
                defuser = str(_as_dict(payload.get("bomb")).get("player") or "")
                if provider_id and defuser == provider_id and self._defused_at is None:
                    self._defused_at = now
            if phase == "over":
                event = self._finish_round(app_name, now) or event
                self._round_done = True
        self._last_bomb_state = str(round_info.get("bomb") or "")
        self._last_round_phase = phase
        return event


class Dota2GSIAnalyzer:
    """Stateful analyzer for Dota 2 Game State Integration JSON payloads."""

    def __init__(self, min_kill_streak: int = 3) -> None:
        self.min_kill_streak = max(1, min_kill_streak)
        self._last_kill_streak: int = 0

    def inspect(self, payload: dict[str, Any]) -> tuple[str, str] | None:
        player = _as_dict(payload.get("player"))
        streak = _as_int(player.get("kill_streak"))
        if streak >= self.min_kill_streak and streak > self._last_kill_streak:
            self._last_kill_streak = streak
            names = {3: "KillingSpree", 4: "Dominating", 5: "MegaKill", 6: "Unstoppable", 7: "WickedSick", 8: "MonsterKill", 9: "Godlike", 10: "BeyondGodlike"}
            return "Dota 2", names.get(streak, f"Streak{streak}")
        if streak < self._last_kill_streak:
            self._last_kill_streak = streak
        return None


def generate_cs2_gsi_config(host: str = "127.0.0.1", port: int = 7421) -> str:
    """Generate a ready-to-drop Valve KeyValues GSI config for Counter-Strike 2."""
    return f'''"Clipz Auto-Clipper"
{{
    "uri" "http://{host}:{port}/gsi"
    "timeout" "5.0"
    "buffer" "0.1"
    "throttle" "0.2"
    "heartbeat" "30.0"
    "data"
    {{
        "provider" "1"
        "map" "1"
        "round" "1"
        "player_id" "1"
        "player_state" "1"
        "player_match_stats" "1"
    }}
}}
'''


def generate_dota2_gsi_config(host: str = "127.0.0.1", port: int = 7421) -> str:
    """Generate a ready-to-drop Valve KeyValues GSI config for Dota 2 (needs the -gamestateintegration launch option)."""
    return f'''"Clipz Auto-Clipper"
{{
    "uri" "http://{host}:{port}/gsi"
    "timeout" "5.0"
    "buffer" "0.1"
    "throttle" "0.2"
    "heartbeat" "30.0"
    "data"
    {{
        "provider" "1"
        "map" "1"
        "player" "1"
        "hero" "1"
        "abilities" "1"
        "items" "1"
    }}
}}
'''


def install_cs2_gsi_config(target_dir: Path, host: str = "127.0.0.1", port: int = 7421) -> Path:
    """Write the Clipz GSI config into a CS2 cfg folder and retire the pre-rename duplicate."""
    target_dir.mkdir(parents=True, exist_ok=True)
    out = target_dir / "gamestate_integration_clipz.cfg"
    out.write_text(generate_cs2_gsi_config(host, port), encoding="utf-8")
    # The old CachyClip config posts the same events to the same port, doubling every payload.
    (target_dir / "gamestate_integration_cachyclip.cfg").unlink(missing_ok=True)
    return out


class LogRuleMatcher:
    """Compiles and evaluates regex rules against game log lines."""

    def __init__(self, game: str, rules: list[dict[str, str]]) -> None:
        self.game = game
        self.compiled: list[tuple[str, re.Pattern[str]]] = []
        self.invalid: list[str] = []
        for rule in rules:
            label = str(rule.get("label") or "AutoClip")
            pattern = str(rule.get("pattern") or "")
            if not pattern:
                continue
            try:
                self.compiled.append((label, re.compile(pattern, re.IGNORECASE)))
            except re.error as exc:
                self.invalid.append(f"{label}: {exc}")

    def match_line(self, line: str) -> str | None:
        for label, regex in self.compiled:
            if regex.search(line):
                return label
        return None


def calculate_pcm16_rms_db(pcm_bytes: bytes) -> float:
    """Calculate RMS loudness in dBFS for 16-bit signed little-endian PCM bytes."""
    count = len(pcm_bytes) // 2
    if count == 0:
        return -120.0
    samples = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    if mean_sq <= 0:
        return -120.0
    rms = math.sqrt(mean_sq) / 32768.0
    return round(20.0 * math.log10(max(rms, 1e-6)), 2)


class AutoClipEngine:
    """Runs enabled auto-clip watchers in lightweight background daemon threads."""

    def __init__(
        self,
        cfg: dict[str, Any],
        on_trigger: Callable[..., None],
    ) -> None:
        self.cfg = cfg
        self.ac = cfg.get("autoclip", {})
        self.on_trigger = on_trigger
        self.gate = CooldownGate(float(self.ac.get("cooldown_seconds", 15)))
        self.delay_sec = max(0.0, float(self.ac.get("post_event_delay_seconds", 4)))
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._gsi_server: ThreadingHTTPServer | None = None
        # Live state surfaced to the desktop app through the daemon status file.
        self._gsi_state: dict[str, Any] = {"listening": False, "error": "", "last_payload_at": 0.0, "last_game": ""}
        self._watcher_states: list[dict[str, Any]] = []
        self._audio_state: dict[str, Any] = {"running": False, "error": ""}
        self.last_event: dict[str, Any] | None = None
        self.events_fired = 0

    def status(self) -> dict[str, Any]:
        """Snapshot of every auto-clip source for the desktop app and diagnostics."""
        return {
            "enabled": bool(self.ac.get("enabled", True)),
            "gsi": {
                "enabled": bool(self.ac.get("gsi_enabled", True)),
                "host": str(self.ac.get("gsi_host", "127.0.0.1")),
                "port": _as_int(self.ac.get("gsi_port", 7421)),
                **self._gsi_state,
            },
            "watchers": [dict(w) for w in self._watcher_states],
            "audio": {"enabled": bool(self.ac.get("audio_spike_enabled", False)), **self._audio_state},
            "last_event": dict(self.last_event) if self.last_event else None,
            "events": self.events_fired,
        }

    def _fire(self, game: str, label: str, window: tuple[float, float] | None = None) -> None:
        """`window` is the (start, end) epoch time the saved clip must cover; without one, the usual delay applies."""
        if not self.gate.allow():
            return

        def _delayed() -> None:
            if window is None:
                if self.delay_sec > 0 and self._stop_event.wait(self.delay_sec):
                    return
            else:
                # Make sure the recorder has footage up to the end of the window before saving.
                if self._stop_event.wait(max(0.0, window[1] + 1.0 - time.time())):
                    return
            self.last_event = {"game": game, "label": label, "timestamp": time.time()}
            self.events_fired += 1
            if window is None:
                self.on_trigger(game, label)
            else:
                saved_at = time.time()
                # Seconds before the save moment at which the clip starts / ends.
                self.on_trigger(game, label, saved_at - window[0], max(0.0, saved_at - window[1]))  # type: ignore[call-arg]

        t = threading.Thread(target=_delayed, daemon=True)
        t.start()

    def _start_gsi_server(self) -> None:
        host = str(self.ac.get("gsi_host", "127.0.0.1"))
        port = int(self.ac.get("gsi_port", 7421))
        cs2 = CS2GSIAnalyzer(
            min_multikill=int(self.ac.get("gsi_min_multikill", 3)),
            clip_defuse=bool(self.ac.get("gsi_clip_bomb_defuse", True)),
        )
        dota2 = Dota2GSIAnalyzer(
            min_kill_streak=int(self.ac.get("gsi_dota_min_kill_streak", 3)),
        )
        engine = self

        class GSIHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except (TypeError, ValueError):
                    self.send_response(400)
                    self.end_headers()
                    return
                if length <= 0 or length > 262144:
                    self.send_response(400)
                    self.end_headers()
                    return
                raw = self.rfile.read(length)
                try:
                    payload = json.loads(raw.decode("utf-8", errors="ignore"))
                except json.JSONDecodeError:
                    self.send_response(400)
                    self.end_headers()
                    return
                if not isinstance(payload, dict):
                    self.send_response(400)
                    self.end_headers()
                    return

                provider = _as_dict(payload.get("provider"))
                engine._gsi_state["last_payload_at"] = time.time()
                engine._gsi_state["last_game"] = str(provider.get("name") or "")
                event: tuple[str, str] | None = None
                if _as_int(provider.get("appid")) == 570:
                    event = dota2.inspect(payload)
                else:
                    event = cs2.inspect(payload)
                if event:
                    engine._fire(event[0], event[1], (event[2], event[3]) if len(event) == 4 else None)

                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                return

        try:
            self._gsi_server = ThreadingHTTPServer((host, port), GSIHandler)
        except OSError as exc:
            # Never let a busy port take the replay buffer down with it.
            self._gsi_state["error"] = f"Cannot listen on {host}:{port} ({exc.strerror or exc})"
            print(f"[clipz] Game-state listener unavailable: {self._gsi_state['error']}", file=sys.stderr, flush=True)
            return
        self._gsi_state["listening"] = True
        t = threading.Thread(target=self._gsi_server.serve_forever, daemon=True, name="clipz-gsi")
        t.start()
        self._threads.append(t)

    def _watch_log_file(self, watcher_cfg: dict[str, Any], state: dict[str, Any]) -> None:
        path = expand_path(str(watcher_cfg.get("path", "")))
        game = str(watcher_cfg.get("game") or watcher_cfg.get("name") or "Game")
        matcher = LogRuleMatcher(game, list(watcher_cfg.get("rules", [])))
        if matcher.invalid:
            state["error"] = "Invalid pattern: " + matcher.invalid[0]
        if not matcher.compiled:
            state["error"] = state["error"] or "No valid event rules"
            return

        last_inode: int | None = None
        offset = 0
        was_missing = False
        while not self._stop_event.is_set():
            if path.is_file():
                state["exists"] = True
                try:
                    st = path.stat()
                    if last_inode is None:
                        # A log that already existed is tailed from its end so old lines never trigger
                        # clips; one that appears after startup (a game launching) is read from the top.
                        last_inode = st.st_ino
                        offset = 0 if was_missing else st.st_size
                    elif st.st_ino != last_inode or st.st_size < offset:
                        last_inode = st.st_ino
                        offset = 0

                    if st.st_size > offset:
                        with path.open("r", encoding="utf-8", errors="ignore") as fh:
                            fh.seek(offset)
                            while True:
                                line_start = fh.tell()
                                line = fh.readline()
                                if not line:
                                    break
                                if not line.endswith("\n"):
                                    # The game is mid-write; read this line again once it is complete.
                                    offset = line_start
                                    break
                                offset = fh.tell()
                                matched = matcher.match_line(line)
                                if matched:
                                    state["matches"] = int(state.get("matches", 0)) + 1
                                    self._fire(game, matched)
                except OSError:
                    pass
            else:
                state["exists"] = False
                was_missing = True
            self._stop_event.wait(0.5)

    def _watch_audio_spikes(self) -> None:
        threshold_db = float(self.ac.get("audio_spike_threshold_db", -6.0))
        duration_ms = max(50, int(self.ac.get("audio_spike_duration_ms", 250)))
        source = str(self.ac.get("audio_spike_source", "@DEFAULT_AUDIO_SOURCE@"))

        cmd: list[str] | None = None
        if shutil.which("pw-record"):
            cmd = ["pw-record", "--format=s16", "--rate=16000", "--channels=1"]
            if source and source != "@DEFAULT_AUDIO_SOURCE@":
                cmd.extend(["--target", source])
            cmd.append("-")
        elif shutil.which("parec"):
            device = "@DEFAULT_SOURCE@" if source in ("", "@DEFAULT_AUDIO_SOURCE@") else source
            cmd = ["parec", "--format=s16le", "--rate=16000", "--channels=1", f"--device={device}"]
        if not cmd:
            self._audio_state["error"] = (
                "Audio spike clipping isn't available on Windows yet"
                if sys.platform == "win32"
                else "Install pipewire (pw-record) or pulseaudio-utils (parec)"
            )
            return

        # 100ms chunks at 16kHz 16-bit mono = 3200 bytes
        chunk_bytes = 3200
        needed_chunks = max(1, math.ceil(duration_ms / 100))
        hot_chunks = 0

        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self._audio_state["error"] = f"Unable to start {cmd[0]}: {exc}"
            return
        self._audio_state["running"] = True
        try:
            assert proc.stdout is not None
            while not self._stop_event.is_set():
                buf = proc.stdout.read(chunk_bytes)
                if not buf:
                    self._audio_state["error"] = "Audio capture stopped unexpectedly"
                    break
                db = calculate_pcm16_rms_db(buf)
                if db >= threshold_db:
                    hot_chunks += 1
                    if hot_chunks >= needed_chunks:
                        self._fire("", str(self.ac.get("audio_spike_label") or "AudioSpike"))
                        hot_chunks = 0
                else:
                    hot_chunks = 0
        finally:
            self._audio_state["running"] = False
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()

    def start(self) -> None:
        if not self.ac.get("enabled", True):
            return
        if self.ac.get("gsi_enabled", True):
            self._start_gsi_server()
        for watcher in self.ac.get("log_watchers", []):
            if not watcher.get("enabled", False):
                continue
            state: dict[str, Any] = {
                "name": str(watcher.get("name") or "Watcher"),
                "game": str(watcher.get("game") or ""),
                "path": str(watcher.get("path") or ""),
                "exists": False,
                "matches": 0,
                "error": "",
            }
            self._watcher_states.append(state)
            t = threading.Thread(
                target=self._watch_log_file,
                args=(watcher, state),
                daemon=True,
                name=f"clipz-log-{state['name']}",
            )
            t.start()
            self._threads.append(t)
        if self.ac.get("audio_spike_enabled", False):
            t = threading.Thread(target=self._watch_audio_spikes, daemon=True, name="clipz-audio-spike")
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop_event.set()
        if self._gsi_server:
            self._gsi_server.shutdown()
            self._gsi_server.server_close()
            self._gsi_server = None
            self._gsi_state["listening"] = False
