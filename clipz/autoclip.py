"""Auto-clipping engine: CS2/Dota2 local GSI listener, game log regex watcher, and PipeWire audio spike detector."""

from __future__ import annotations

import json
import math
import re
import shutil
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from .config import expand_path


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
    """Stateful analyzer for Counter-Strike 2 Game State Integration JSON payloads."""

    def __init__(self, min_multikill: int = 3, clip_defuse: bool = True) -> None:
        self.min_multikill = max(2, min_multikill)
        self.clip_defuse = clip_defuse
        self._last_round_kills: int = 0
        self._last_bomb_state: str = ""
        self._last_round_phase: str = ""

    def inspect(self, payload: dict[str, Any]) -> tuple[str, str] | None:
        """Return (game_name, trigger_label) if a highlight event occurred, else None."""
        provider = payload.get("provider", {})
        app_name = str(provider.get("name") or "Counter-Strike 2")
        player = payload.get("player", {})
        state = player.get("state", {})
        round_info = payload.get("round", {})

        round_phase = str(round_info.get("phase") or "")
        if round_phase == "freezetime" and self._last_round_phase != "freezetime":
            self._last_round_kills = 0
        self._last_round_phase = round_phase

        round_kills = int(state.get("round_kills") or 0)
        if round_kills >= self.min_multikill and round_kills > self._last_round_kills:
            self._last_round_kills = round_kills
            labels = {2: "DoubleKill", 3: "TripleKill", 4: "QuadKill", 5: "Ace"}
            label = labels.get(round_kills, f"{round_kills}K")
            return app_name, label
        if round_kills < self._last_round_kills:
            self._last_round_kills = round_kills

        bomb_state = str(round_info.get("bomb") or "")
        if self.clip_defuse and bomb_state == "defused" and self._last_bomb_state != "defused":
            self._last_bomb_state = bomb_state
            return app_name, "BombDefuse"
        self._last_bomb_state = bomb_state

        return None


class Dota2GSIAnalyzer:
    """Stateful analyzer for Dota 2 Game State Integration JSON payloads."""

    def __init__(self, min_kill_streak: int = 3) -> None:
        self.min_kill_streak = max(1, min_kill_streak)
        self._last_kill_streak: int = 0

    def inspect(self, payload: dict[str, Any]) -> tuple[str, str] | None:
        player = payload.get("player", {})
        streak = int(player.get("kill_streak") or 0)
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


class LogRuleMatcher:
    """Compiles and evaluates regex rules against game log lines."""

    def __init__(self, game: str, rules: list[dict[str, str]]) -> None:
        self.game = game
        self.compiled: list[tuple[str, re.Pattern[str]]] = []
        for rule in rules:
            label = str(rule.get("label") or "AutoClip")
            pattern = str(rule.get("pattern") or "")
            if pattern:
                self.compiled.append((label, re.compile(pattern, re.IGNORECASE)))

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
        on_trigger: Callable[[str, str], None],
    ) -> None:
        self.cfg = cfg
        self.ac = cfg.get("autoclip", {})
        self.on_trigger = on_trigger
        self.gate = CooldownGate(float(self.ac.get("cooldown_seconds", 15)))
        self.delay_sec = max(0.0, float(self.ac.get("post_event_delay_seconds", 4)))
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._gsi_server: ThreadingHTTPServer | None = None

    def _fire(self, game: str, label: str) -> None:
        if not self.gate.allow():
            return

        def _delayed() -> None:
            if self.delay_sec > 0:
                if self._stop_event.wait(self.delay_sec):
                    return
            self.on_trigger(game, label)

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

                provider = payload.get("provider", {})
                try:
                    appid = int(provider.get("appid") or 0)
                except (TypeError, ValueError):
                    appid = 0
                event: tuple[str, str] | None = None
                if appid == 570:
                    event = dota2.inspect(payload)
                else:
                    event = cs2.inspect(payload)
                if event:
                    engine._fire(event[0], event[1])

                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._gsi_server = ThreadingHTTPServer((host, port), GSIHandler)
        t = threading.Thread(target=self._gsi_server.serve_forever, daemon=True, name="clipz-gsi")
        t.start()
        self._threads.append(t)

    def _watch_log_file(self, watcher_cfg: dict[str, Any]) -> None:
        path = expand_path(str(watcher_cfg.get("path", "")))
        game = str(watcher_cfg.get("game") or watcher_cfg.get("name") or "Game")
        matcher = LogRuleMatcher(game, list(watcher_cfg.get("rules", [])))
        if not matcher.compiled:
            return

        last_inode: int | None = None
        offset = 0
        while not self._stop_event.is_set():
            if path.is_file():
                try:
                    st = path.stat()
                    if last_inode is None:
                        # Start tailing at EOF so old log entries never trigger clips on startup
                        last_inode = st.st_ino
                        offset = st.st_size
                    elif st.st_ino != last_inode or st.st_size < offset:
                        last_inode = st.st_ino
                        offset = 0

                    if st.st_size > offset:
                        with path.open("r", encoding="utf-8", errors="ignore") as fh:
                            fh.seek(offset)
                            for line in fh:
                                matched = matcher.match_line(line)
                                if matched:
                                    self._fire(game, matched)
                            offset = fh.tell()
                except OSError:
                    pass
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
            cmd = ["parec", "--format=s16le", "--rate=16000", "--channels=1", f"--device={source}"]
        if not cmd:
            return

        # 100ms chunks at 16kHz 16-bit mono = 3200 bytes
        chunk_bytes = 3200
        needed_chunks = max(1, math.ceil(duration_ms / 100))
        hot_chunks = 0

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            assert proc.stdout is not None
            while not self._stop_event.is_set():
                buf = proc.stdout.read(chunk_bytes)
                if not buf:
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
            if watcher.get("enabled", False):
                t = threading.Thread(
                    target=self._watch_log_file,
                    args=(watcher,),
                    daemon=True,
                    name=f"clipz-log-{watcher.get('name', 'watcher')}",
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
