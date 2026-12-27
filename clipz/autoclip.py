"""Automatic clips: listens to the games, to logs and to the microphone, and asks for a clip when something happens.

`moments` decides what belongs in one clip, and `gamestate` listens to Counter-Strike 2 and Dota 2 at all times. Every
other game has a listener in `games_live`, which runs only while that game does.
"""

from __future__ import annotations

import math
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import macos, sysinfo
from .config import DEFAULT_CONFIG, expand_path
from .games import canonical_game
from .games_live import profile_of, settings_for
from .games_live.base import Play, RunningGame, Source
from .games_live.files import LogFile
from .games_live.sources import open_sources
from .gamestate import (
    CS2GSIAnalyzer,
    Dota2GSIAnalyzer,
    GameStateListener,
    generate_cs2_gsi_config,
    generate_dota2_gsi_config,
    install_cs2_gsi_config,
)
from .moments import ClipRequest, Collector, buffer_seconds, remember

__all__ = [
    "AutoClipEngine",
    "CS2GSIAnalyzer",
    "CooldownGate",
    "Dota2GSIAnalyzer",
    "LogRuleMatcher",
    "calculate_pcm16_rms_db",
    "generate_cs2_gsi_config",
    "generate_dota2_gsi_config",
    "install_cs2_gsi_config",
]


class CooldownGate:
    """Lets something through only so often."""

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


def _comes_with_clipz(watcher: dict[str, Any]) -> bool:
    """Whether a log watcher is one that every player has, and not one that they have made or changed."""
    own = ("name", "rules")
    return any(all(watcher.get(key) == each[key] for key in own) for each in DEFAULT_CONFIG["autoclip"]["log_watchers"])


class AutoClipEngine:
    """Everything that notices plays. It runs in threads of its own, and nothing that goes wrong here stops the recorder."""

    _TICK = 0.25
    _SILENCE = 120.0  # Counter-Strike 2 and Dota 2 report every 30 seconds at least, but take a while to start

    def __init__(self, cfg: dict[str, Any], on_trigger: Callable[[ClipRequest], None]) -> None:
        self.cfg, self.on_trigger = cfg, on_trigger
        self.ac: dict[str, Any] = cfg.get("autoclip", {})
        self.hold = buffer_seconds(cfg)  # how many seconds the replay buffer has to hold for the game that is running
        self.last_event: dict[str, Any] | None = None
        self.events_fired = 0
        self.gate = CooldownGate(float(self.ac.get("cooldown_seconds", 15)))
        self._game: RunningGame | None = None
        self._sources: list[Source] = []
        self._collectors: dict[str, Collector] = {}
        self._lock = threading.Lock()  # for the collectors, which every source reports to from its own thread
        self._stopping = threading.Event()
        self._loud_stop: threading.Event | None = None  # there while the microphone is being listened to
        self._watchers: list[dict[str, Any]] = []
        self._audio_state: dict[str, Any] = {"running": False, "error": ""}
        self._game_state = GameStateListener(
            str(self.ac.get("gsi_host", "127.0.0.1")),
            int(self.ac.get("gsi_port", 7421)),
            self._hear,
            min_kill_streak=int(self.ac.get("gsi_dota_min_kill_streak", 3)),
        )

    # -------------------------------------------------------------- start and stop

    def start(self) -> None:
        if not self.ac.get("enabled", True):
            return
        self._run(self._keep_saving, name="clipz-moments")
        if self.ac.get("gsi_enabled", True):
            self._game_state.start()
        for watcher in self.ac.get("log_watchers", []):
            if watcher.get("enabled", False):
                self._start_watcher(watcher)
        self._listen_for_loud_moments(bool(self.ac.get("audio_spike_enabled", False)))

    @staticmethod
    def _run(work: Callable[..., None], *arguments: Any, name: str) -> None:
        threading.Thread(target=work, args=arguments, daemon=True, name=name).start()

    def stop(self) -> None:
        """Stop listening, and save what has been caught until now."""
        for source in self._sources:
            source.stop()
        self._game_state.stop()
        self._listen_for_loud_moments(False)
        self._stopping.set()
        with self._lock:
            now = time.time()
            last = [request for collector in self._collectors.values() for request in collector.finish(now)]
        self._save(last)

    def follow(self, game: RunningGame | None) -> None:
        """Listen to the game that is being played now, and no longer to the one before."""
        before = self._game
        if (before and (before.name, before.pid)) == (game and (game.name, game.pid)):
            return
        for source in self._sources:
            source.stop()
        self._game, self._sources = game, []
        if before and (game is None or game.name != before.name):
            with self._lock:
                collector = self._collectors.get(before.name)
                last = collector.finish(time.time()) if collector else []
            self._save(last)
        self.hold = buffer_seconds(self.cfg, game.name if game else "")
        if not self.ac.get("enabled", True):
            return
        settings = settings_for(self.cfg, game.name if game else "")
        if game:
            try:
                self._sources = open_sources(settings, game, lambda play: self._hear(game.name, [play]))
                for source in self._sources:
                    source.start()
            except Exception as exc:  # noqa: BLE001 (one game that Clipz can't listen to is no reason to stop recording)
                print(f"[clipz] Clipz cannot listen to {game.name}: {exc}", file=sys.stderr, flush=True)
        loud_here = game is not None and settings.enabled and settings.loud
        self._listen_for_loud_moments(loud_here or bool(self.ac.get("audio_spike_enabled", False)))

    # -------------------------------------------------------------- from plays to clips

    def _hear(self, game: str, plays: Iterable[Play], busy_until: float | None = None) -> None:
        """Take in what has just happened in `game`, which goes on as one moment until `busy_until`."""
        with self._lock:
            now, name = time.time(), canonical_game(game)
            if name not in self._collectors:
                self._collectors[name] = Collector(self.cfg, name)
            collector = self._collectors[name]
            for play in plays:
                remember(play.at, name, collector.label(play), collector.rank(play))
                collector.add(play, now)
            if busy_until is not None:  # after the plays: the last kill of a round arrives together with its end
                collector.busy_until = busy_until

    def _keep_saving(self) -> None:
        while not self._stopping.wait(self._TICK):
            with self._lock:
                now = time.time()
                due = [request for collector in self._collectors.values() for request in collector.due(now)]
            self._save(due)

    def _save(self, requests: list[ClipRequest]) -> None:
        for request in requests:
            self.last_event = {"game": request.game, "label": request.trigger, "timestamp": time.time()}
            self.events_fired += 1
            try:
                self.on_trigger(request)
            except Exception as exc:  # noqa: BLE001 (the next clip may work again)
                print(f"[clipz] {request.trigger} could not be saved: {exc}", file=sys.stderr, flush=True)

    # -------------------------------------------------------------- logs

    def _start_watcher(self, watcher: dict[str, Any]) -> None:
        state: dict[str, Any] = {
            "name": str(watcher.get("name") or "Watcher"),
            "game": canonical_game(str(watcher.get("game") or "")),
            "path": str(watcher.get("path") or ""),
            "exists": False,
            "matches": 0,
            "error": "",
        }
        self._watchers.append(state)
        self._run(self._watch_log, watcher, state, name=f"clipz-log-{state['name']}")

    def _watch_log(self, watcher: dict[str, Any], state: dict[str, Any]) -> None:
        path = expand_path(state["path"])
        game = state["game"] or state["name"]
        matcher = LogRuleMatcher(game, list(watcher.get("rules", [])))
        if matcher.invalid:
            state["error"] = "This pattern is not valid: " + matcher.invalid[0]
        if not matcher.compiled:
            state["error"] = state["error"] or "There is no rule to look for"
            return
        replaceable = _comes_with_clipz(watcher)
        log = LogFile(path)
        while True:
            for line in log.new_lines():
                label = matcher.match_line(line)
                if label is None or (replaceable and self._listens_to(game)):
                    continue
                state["matches"] += 1
                if self.gate.allow():
                    self._hear(game, [Play("log", time.time(), label)])
            state["exists"] = path.is_file()
            if self._stopping.wait(0.5):
                return

    def _listens_to(self, game: str) -> bool:
        """Whether the game has a listener of its own right now, which knows more than a rule for its log."""
        return any(source.profile.name == game and source.profile.source != "screen" for source in list(self._sources))

    # -------------------------------------------------------------- loud moments

    def _listen_for_loud_moments(self, wanted: bool) -> None:
        if wanted == (self._loud_stop is not None):
            return
        if self._loud_stop is not None:
            self._loud_stop.set()
            self._loud_stop = None
        else:
            self._loud_stop = threading.Event()
            self._run(self._watch_audio_spikes, self._loud_stop, name="clipz-loud")

    def _hear_a_loud_moment(self) -> None:
        if self.gate.allow():
            label, game = str(self.ac.get("audio_spike_label") or "AudioSpike"), self._game
            self._hear(game.name if game else "", [Play("loud", time.time(), label)])

    def _watch_audio_spikes(self, stop: threading.Event) -> None:
        threshold_db = float(self.ac.get("audio_spike_threshold_db", -6.0))
        duration_ms = max(50, int(self.ac.get("audio_spike_duration_ms", 250)))
        cmd = self._microphone_command(stop)
        if not cmd:
            return

        # 100ms chunks at 16kHz 16-bit mono = 3200 bytes
        chunk_bytes = 3200
        needed_chunks = max(1, math.ceil(duration_ms / 100))
        hot_chunks = 0

        # The helper on macOS ends when its input closes, so it can never be left behind.
        feed = subprocess.PIPE if sysinfo.IS_MACOS else subprocess.DEVNULL
        try:
            proc = subprocess.Popen(cmd, stdin=feed, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self._audio_state["error"] = f"{Path(cmd[0]).name} did not start: {exc}"
            return
        self._audio_state["running"] = True
        try:
            assert proc.stdout is not None
            while not stop.is_set():
                buf = proc.stdout.read(chunk_bytes)
                if not buf:
                    self._audio_state["error"] = "The microphone stopped unexpectedly"
                    break
                if calculate_pcm16_rms_db(buf) < threshold_db:
                    hot_chunks = 0
                    continue
                hot_chunks += 1
                if hot_chunks >= needed_chunks:
                    self._hear_a_loud_moment()
                    hot_chunks = 0
        finally:
            self._audio_state["running"] = False
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()

    def _microphone_command(self, stop: threading.Event) -> list[str]:
        """What prints the sound of the microphone. Without it, the state says why."""
        source = str(self.ac.get("audio_spike_source", "@DEFAULT_AUDIO_SOURCE@"))
        usual = source in ("", "@DEFAULT_AUDIO_SOURCE@")
        if sysinfo.IS_MACOS:
            helper = macos.helper_path()
            if helper:
                command = [helper, "listen", "--rate", "16000", "--microphone", "default" if usual else source]
                return command if self._microphone_allowed(stop) else []
        elif shutil.which("pw-record"):
            target = [] if usual else ["--target", source]
            return ["pw-record", "--format=s16", "--rate=16000", "--channels=1", *target, "-"]
        elif shutil.which("parec"):
            device = "@DEFAULT_SOURCE@" if usual else source
            return ["parec", "--format=s16le", "--rate=16000", "--channels=1", f"--device={device}"]
        if sysinfo.IS_LINUX:
            self._audio_state["error"] = "Install pipewire (pw-record) or pulseaudio-utils (parec)"
        else:
            self._audio_state["error"] = "Clips on loud moments are not available on this system yet"
        return []

    def _microphone_allowed(self, stop: threading.Event) -> bool:
        """Wait until macOS lets Clipz use the microphone. False when nobody wants to know any more."""
        asked = False
        while (state := macos.microphone_state()) != "allowed":
            self._audio_state["error"] = macos.permission_help("microphone")
            if state == "undecided" and not asked:
                asked = True
                macos.ask_for_microphone()
            if stop.wait(10.0):
                return False
        self._audio_state["error"] = ""
        return True

    # -------------------------------------------------------------- for the app

    def status(self) -> dict[str, Any]:
        """What listens to what, and what was heard last."""
        game = self._game
        cues = settings_for(self.cfg, game.name).cues if game else []
        looking = any(source.profile.source == "screen" for source in list(self._sources))
        return {
            "enabled": bool(self.ac.get("enabled", True)),
            "gsi": {
                "enabled": bool(self.ac.get("gsi_enabled", True)),
                "host": str(self.ac.get("gsi_host", "127.0.0.1")),
                "port": int(self.ac.get("gsi_port", 7421)),
                **self._game_state.state,
            },
            "watchers": [dict(state) for state in self._watchers],
            "audio": {
                "enabled": bool(self.ac.get("audio_spike_enabled", False)) or self._loud_stop is not None,
                **self._audio_state,
            },
            "last_event": dict(self.last_event) if self.last_event else None,
            "events": self.events_fired,
            "source": self._source_status(),
            "cues": sum(cue.on for cue in cues) if looking else 0,
        }

    def _source_status(self) -> dict[str, Any] | None:
        """How well the game that is being played can be heard, or None when nothing listens to it."""
        game, sources = self._game, list(self._sources)
        if game is None:
            return None
        if sources:
            return {"game": game.name, **sources[0].status()}
        profile, settings = profile_of(game.name), settings_for(self.cfg, game.name)
        on = settings.enabled and any(settings.plays.values()) and self.ac.get("enabled", True) and self.ac.get("gsi_enabled", True)
        if profile is None or profile.source != "valve" or not on:
            return None
        state = self._game_state.state
        heard_at = state["last_payload_at"] if state["last_game"] == game.name else 0.0
        problem = state["error"]
        if not problem and time.time() - max(heard_at, game.since) > self._SILENCE:
            problem = profile.setup or f"Restart {game.name} once, so that it starts to report to Clipz."
        return {"game": game.name, "heard_at": heard_at, "problem": problem}
