"""Comprehensive unit and real-ffmpeg integration test suite for Clipz."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

from clipz import autostart, daemon, integrations, sysinfo
from clipz.autoclip import (
    AutoClipEngine,
    CS2GSIAnalyzer,
    CooldownGate,
    Dota2GSIAnalyzer,
    LogRuleMatcher,
    calculate_pcm16_rms_db,
    generate_cs2_gsi_config,
    install_cs2_gsi_config,
)
from clipz.cli import main as cli_main
from clipz.config import (
    DEFAULT_CONFIG,
    cache_dir,
    config_dir,
    data_dir,
    dumps_toml,
    load_config,
    runtime_dir,
    save_config,
)
from clipz.db import ClipDatabase
from clipz.detector import SteamApp, _steam_app_for_path, detect_running_steam_game, lookup_steam_app_name, steam_apps
from clipz.global_shortcuts import portal_trigger
from clipz.moments import ClipRequest, Collector
from clipz.namer import build_clip_path, move_and_name_clip, sanitize_segment
from clipz.overlay import read_auto_clip_event, write_auto_clip_event
from clipz.recorder import (
    build_gsr_command,
    handle_post_save_hook,
    pid_file_path,
    read_recorder_pid,
    trigger_save_clip,
    write_pending_trigger,
)
from clipz.tools import (
    compress_for_target_size,
    enforce_storage_quota,
    export_gif,
    probe_media,
    process_audio_tracks,
    trim_clip,
)
from clipz.webui import create_ui_server


def _make_sample_mp4(dest: Path, duration: float = 4.0, keyint: int = 0) -> Path:
    """Create a real 2-audio-track MP4 using ffmpeg for integration testing."""
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=duration={duration}:size=640x360:rate=30",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={duration}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=880:duration={duration}",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map",
        "2:a:0",
        "-c:v",
        "libx264",
        *(["-g", str(keyint)] if keyint else []),
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        str(dest),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Sample MP4 generation failed: {res.stderr}")
    return dest


class TestClipz(unittest.TestCase):
    def setUp(self) -> None:
        # Windows can hold a just-exited child's log file for a moment; don't fail the test over temp cleanup.
        self._tmp = tempfile.TemporaryDirectory(prefix="clipz_test_", ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self._old_env = dict(os.environ)
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")
        os.environ["XDG_CACHE_HOME"] = str(self.root / "cache")
        os.environ["XDG_RUNTIME_DIR"] = str(self.root / "run")
        os.environ["HOME"] = str(self.root / "home")  # or a daemon of the tests sets up the games of whoever runs them
        (self.root / "home").mkdir()

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._old_env)
        self._tmp.cleanup()

    def test_toml_config_roundtrip(self) -> None:
        serialized = dumps_toml(DEFAULT_CONFIG)
        parsed = tomllib.loads(serialized)
        self.assertEqual(parsed["recorder"]["fps"], 60)
        self.assertEqual(parsed["recorder"]["audio_tracks"], ["default_output", "default_input"])
        self.assertEqual(parsed["shortcuts"], DEFAULT_CONFIG["shortcuts"])  # they differ on a Mac
        self.assertEqual(parsed["shortcuts"]["open_settings"], "Ctrl+,")
        self.assertFalse(parsed["shortcuts"]["global_enabled"])
        self.assertEqual(parsed["overlay"]["corner"], "top-right")
        self.assertEqual(len(parsed["autoclip"]["log_watchers"]), 2)
        self.assertEqual(parsed["autoclip"]["gsi_dota_min_kill_streak"], 3)
        self.assertEqual(parsed["autoclip"]["audio_spike_label"], "AudioSpike")
        self.assertEqual(parsed["naming"]["game_aliases"]["eldenring.exe"], "Elden Ring")

        cfg_file = self.root / "custom.toml"
        custom_cfg = {
            **DEFAULT_CONFIG,
            "shortcuts": {**DEFAULT_CONFIG["shortcuts"], "save_clip": "Alt+X"},
        }
        save_config(custom_cfg, cfg_file)
        loaded = load_config(cfg_file)
        self.assertEqual(loaded["general"]["ui_port"], 7420)
        self.assertEqual(loaded["shortcuts"]["save_clip"], "Alt+X")

    def test_game_overlay_event_and_portal_trigger(self) -> None:
        self.assertEqual(portal_trigger("Alt+F10"), "ALT+F10")
        self.assertEqual(portal_trigger("Ctrl+Shift+F"), "CTRL+SHIFT+F")
        self.assertIsNone(read_auto_clip_event())

        event_file = runtime_dir() / "overlay_event.json"
        event_file.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            read_auto_clip_event()

        write_auto_clip_event("Counter-Strike 2", "TripleKill")
        event = read_auto_clip_event()
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event["game"], "Counter-Strike 2")
        self.assertEqual(event["label"], "TripleKill")
        self.assertIsInstance(event["timestamp"], float)
        self.assertEqual(list(event_file.parent.glob(".overlay_event.json.*.tmp")), [])

    def test_legacy_state_and_clip_folders_migrate(self) -> None:
        xdg_bases = {
            "XDG_CONFIG_HOME": self.root / "xdg-config",
            "XDG_DATA_HOME": self.root / "xdg-data",
            "XDG_CACHE_HOME": self.root / "xdg-cache",
            "XDG_RUNTIME_DIR": self.root / "xdg-runtime",
        }
        for variable, base in xdg_bases.items():
            os.environ[variable] = str(base)
            legacy = base / "cachyclip"
            legacy.mkdir(parents=True)
            (legacy / "preserve.txt").write_text(variable, encoding="utf-8")

        for resolve, variable in (
            (config_dir, "XDG_CONFIG_HOME"),
            (data_dir, "XDG_DATA_HOME"),
            (cache_dir, "XDG_CACHE_HOME"),
            (runtime_dir, "XDG_RUNTIME_DIR"),
        ):
            expected = xdg_bases[variable] / "clipz"
            self.assertEqual(resolve(), expected)
            self.assertEqual((expected / "preserve.txt").read_text(encoding="utf-8"), variable)

        home = self.root / "migrated-home"
        os.environ["HOME"] = str(home)
        os.environ["USERPROFILE"] = str(home)  # Windows reads this for the home folder
        old_clips = home / "Videos" / "CachyClip"
        old_clips.mkdir(parents=True)
        (old_clips / "saved.mp4").write_bytes(b"existing clip")
        legacy_config = self.root / "legacy-config.toml"
        legacy_config.write_text('[general]\nclips_dir = "~/Videos/CachyClip"\n', encoding="utf-8")

        loaded = load_config(legacy_config)
        new_clips = home / "Videos" / "Clipz"
        self.assertEqual(loaded["general"]["clips_dir"], "~/Videos/Clipz")
        self.assertEqual((new_clips / "saved.mp4").read_bytes(), b"existing clip")
        self.assertFalse(old_clips.exists())

    def test_steam_detector_and_acf_lookup(self) -> None:
        steamapps = self.root / "steamapps"
        steamapps.mkdir()
        (steamapps / "appmanifest_730.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"730"\n\t"name"\t\t"Counter-Strike 2"\n}\n',
            encoding="utf-8",
        )
        self.assertEqual(lookup_steam_app_name("730", extra_dirs=[steamapps]), "Counter-Strike 2")

        fake_proc = self.root / "proc"
        pid_dir = fake_proc / "12345"
        pid_dir.mkdir(parents=True)
        (pid_dir / "comm").write_text("cs2\n", encoding="utf-8")
        (pid_dir / "environ").write_bytes(b"HOME=/home/user\x00SteamAppId=730\x00DISPLAY=:0\x00")

        if not sysinfo.IS_LINUX:
            return  # the fake /proc below is Linux-only; the others match executables by path (tested separately)
        ctx = detect_running_steam_game(proc_root=fake_proc, steam_dirs=[steamapps])
        self.assertIsNotNone(ctx)
        assert ctx is not None
        self.assertEqual(ctx.game_name, "Counter-Strike 2")
        self.assertTrue(ctx.is_game)
        self.assertEqual(ctx.steam_app_id, "730")

    def test_auto_naming_and_collisions(self) -> None:
        self.assertEqual(sanitize_segment("Counter-Strike: 2 / Test!"), "Counter-Strike_2_Test")
        cfg = load_config()
        cfg["general"]["clips_dir"] = str(self.root / "clips")
        ts = dt.datetime(2026, 12, 2, 21, 14, 8)

        p1 = build_clip_path(cfg, game_name="Counter-Strike 2", trigger="TripleKill", ext="mp4", timestamp=ts)
        self.assertEqual(p1.parent.name, "Counter-Strike_2")
        self.assertEqual(p1.name, "Counter-Strike_2_TripleKill_2026-12-02_21-14-08.mp4")
        p1.write_bytes(b"dummy")

        p2 = build_clip_path(cfg, game_name="Counter-Strike 2", trigger="TripleKill", ext="mp4", timestamp=ts)
        self.assertEqual(p2.name, "Counter-Strike_2_TripleKill_2026-12-02_21-14-08_1.mp4")

    def test_gsr_command_builder(self) -> None:
        cfg = load_config()
        staging = self.root / "staging"
        hook = self.root / "clipz-hook"
        cmd = build_gsr_command(cfg, staging, hook)
        self.assertEqual(cmd[0], "gpu-screen-recorder")
        self.assertIn("-r", cmd)
        self.assertIn("60", cmd)
        self.assertIn("-sc", cmd)
        self.assertIn(str(hook), cmd)
        self.assertEqual(cmd.count("-a"), 2)
        self.assertEqual(cmd[-2:], ["-o", str(staging)])

    def _dont_wait_for_more_plays(self) -> None:
        """A clip waits some seconds for another play that may follow. Nobody wants to do that in a unit test."""
        shorter = patch.multiple("clipz.moments", _JOIN=0.1, _MULTI_KILL=0.1, _SETTLE=0.1)
        shorter.start()
        self.addCleanup(shorter.stop)

    def _cs2_clips(self, *reports: tuple[float, dict]) -> list[tuple[float, ClipRequest]]:
        """The clips that these reports of Counter-Strike 2 make, each with when it is saved. Nothing really waits."""
        cfg = load_config()
        cfg["autoclip"].update(seconds_before=5, post_event_delay_seconds=5)
        analyzer, collector = CS2GSIAnalyzer(), Collector(cfg, "Counter-Strike 2")
        clips, now = [], reports[0][0]
        for at, report in (*reports, (reports[-1][0] + 120.0, {})):
            while now < at:
                clips += [(now, clip) for clip in collector.due(now)]
                now += 0.25
            for play in analyzer.inspect(report, now=at):
                collector.add(play, at)
            collector.busy_until = analyzer.busy_until
        return clips

    def test_autoclip_analyzers_and_audio_rms(self) -> None:
        def payload(kills: int, phase: str = "live") -> dict:
            return {
                "provider": {"name": "Counter-Strike 2"},
                "round": {"phase": phase},
                "player": {"state": {"round_kills": kills}},
            }

        # Kills during the round save nothing yet; one clip comes when the round is over, and only one.
        first_round = (
            (90.0, payload(0)), (100.0, payload(2)), (110.0, payload(3)), (111.0, payload(3)), (120.0, payload(5)),
            (130.0, payload(5, "over")), (131.0, payload(5, "over")),
        )  # fmt: skip
        # Next round: a quiet round makes no clip.
        quiet_round = (150.0, payload(0, "freezetime")), (160.0, payload(1)), (170.0, payload(1, "over"))
        [(saved_at, clip)] = self._cs2_clips(*first_round, *quiet_round)
        self.assertEqual((clip.game, clip.trigger), ("Counter-Strike 2", "Ace"))
        self.assertGreaterEqual(saved_at, 130.0, "not while the round goes on")
        self.assertAlmostEqual(clip.start, 100.0 - 5.0)  # 5 s before the round's first kill
        self.assertAlmostEqual(clip.end, 120.0 + 5.0)  # 5 s after the last kill, not the end of the round

        def streaks(analyzer: Dota2GSIAnalyzer, kills: int) -> list[str]:
            """What Dota 2 calls so many kills without dying, one after the other."""
            reports = [{"player": {"kills": number, "kill_streak": number}} for number in range(kills + 1)]
            plays = [play for number, each in enumerate(reports) for play in analyzer.inspect(each, now=100.0 * number)]
            return [play.label for play in plays if play.key == "streak"]

        self.assertEqual(streaks(Dota2GSIAnalyzer(), 3), ["KillingSpree"])
        self.assertEqual(streaks(Dota2GSIAnalyzer(min_kill_streak=4), 3), [])
        self.assertEqual(streaks(Dota2GSIAnalyzer(min_kill_streak=4), 4), ["Dominating"])

        matcher = LogRuleMatcher("Minecraft", [{"label": "Advancement", "pattern": r"has made the advancement \[.+\]"}])
        self.assertEqual(matcher.match_line("[21:00:00] Steve has made the advancement [Diamonds!]"), "Advancement")
        self.assertIsNone(matcher.match_line("[21:00:01] Steve joined the game"))

        gate = CooldownGate(10.0)
        self.assertTrue(gate.allow(now=100.0))
        self.assertFalse(gate.allow(now=105.0))
        self.assertTrue(gate.allow(now=111.0))

        silence = b"\x00\x00" * 160
        loud = struct.pack("<160h", *([28000] * 160))
        self.assertLess(calculate_pcm16_rms_db(silence), -90.0)
        self.assertGreater(calculate_pcm16_rms_db(loud), -3.0)

        gsi_cfg = generate_cs2_gsi_config("127.0.0.1", 7421)
        self.assertIn("http://127.0.0.1:7421/gsi", gsi_cfg)

    def test_live_autoclip_gsi_and_log_watcher(self) -> None:
        log_file = self.root / "mc.log"
        log_file.write_text("old line has made the advancement [Stone Age]\n", encoding="utf-8")

        cfg = load_config()
        cfg["autoclip"]["cooldown_seconds"] = 0
        cfg["autoclip"]["post_event_delay_seconds"] = 0
        cfg["autoclip"]["gsi_port"] = 0  # We'll test direct port below
        # Pick a free port
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        cfg["autoclip"]["gsi_port"] = port
        cfg["autoclip"]["log_watchers"] = [
            {
                "name": "MC",
                "game": "Minecraft",
                "path": str(log_file),
                "enabled": True,
                "rules": [{"label": "Advancement", "pattern": r"has made the advancement \[.+\]"}],
            }
        ]

        fired: list[tuple[str, str]] = []
        done = threading.Event()

        def on_trig(clip: ClipRequest) -> None:
            fired.append((clip.game, clip.trigger))
            if len(fired) >= 2:
                done.set()

        def report(kills: int, phase: str = "live") -> None:
            payload = {"provider": {"name": "Counter-Strike 2"}, "round": {"phase": phase}, "player": {"state": {"round_kills": kills}}}
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/gsi",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)

        engine = AutoClipEngine(cfg, on_trigger=on_trig)
        self._dont_wait_for_more_plays()
        engine.start()
        try:
            time.sleep(0.3)
            # 1. Trigger via GSI HTTP POST
            report(0)
            report(4)
            time.sleep(0.8)  # longer than a clip waits for more plays here
            self.assertEqual(fired, [], "nothing is clipped until the round ends")
            report(4, "over")

            # 2. Trigger via appended log line
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write("[21:10:00] Player has made the advancement [Cover Me with Diamonds]\n")
            done.wait(timeout=3.0)
        finally:
            engine.stop()

        # Once each, and nothing for the line that was in the log before.
        self.assertEqual(sorted(fired), [("Counter-Strike 2", "QuadKill"), ("Minecraft", "Advancement")])

    def test_end_to_end_hook_tools_quota_and_webui(self) -> None:
        cfg = load_config()
        cfg["general"]["clips_dir"] = str(self.root / "clips")
        cfg["general"]["notify"] = False
        cfg["general"]["auto_cleanup"] = False

        staging = self.root / "staging"
        staging.mkdir()
        raw_clip = _make_sample_mp4(staging / "Replay_2026-12-02.mp4", duration=4.0)

        write_pending_trigger(trigger="Ace", game_override="Counter-Strike 2")
        db = ClipDatabase(self.root / "data" / "clips.db")
        res = handle_post_save_hook(raw_clip, "replay", cfg, db=db)

        saved_path = Path(res["filepath"])
        self.assertTrue(saved_path.is_file())
        self.assertIn("Counter-Strike_2_Ace_", saved_path.name)

        info = probe_media(saved_path)
        self.assertEqual(info.width, 640)
        self.assertEqual(info.height, 360)
        self.assertEqual(info.audio_tracks, 2)
        self.assertGreater(info.duration_sec, 3.0)

        # Test Trim
        trimmed = trim_clip(saved_path, 0.5, 2.5, accurate=True)
        self.assertTrue(trimmed.is_file())
        self.assertLess(probe_media(trimmed).duration_sec, 2.6)

        # Test Discord Compress (target 1 MB)
        compressed = compress_for_target_size(saved_path, target_mb=1.0, max_height=360)
        self.assertTrue(compressed.is_file())
        self.assertLess(compressed.stat().st_size, 1024 * 1024)

        # Test Multi-track Audio Tools
        nomic = process_audio_tracks(saved_path, mode="mute-mic")
        self.assertEqual(probe_media(nomic).audio_tracks, 1)
        mixed = process_audio_tracks(saved_path, mode="mix")
        self.assertEqual(probe_media(mixed).audio_tracks, 1)
        muted = process_audio_tracks(saved_path, mode="mute-all")
        self.assertEqual(probe_media(muted).audio_tracks, 0)
        mp3 = process_audio_tracks(saved_path, mode="extract-mp3")
        self.assertTrue(mp3.is_file() and mp3.stat().st_size > 1000)

        # Test GIF export
        gif = export_gif(saved_path, 0.0, 1.5, fps=10, width=320)
        self.assertTrue(gif.is_file() and gif.stat().st_size > 1000)

        # Test Web UI HTTP API & Range video streaming
        server = create_ui_server("127.0.0.1", 0, db=db)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as r:
                self.assertEqual(r.status, 200)
                self.assertIn(b"Clipz", r.read())
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/clips") as r:
                clips = json.loads(r.read())["clips"]
                self.assertEqual(len(clips), 1)
                cid = clips[0]["id"]
            # Test Range streaming
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/media/{cid}", headers={"Range": "bytes=0-1023"})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 206)
                self.assertEqual(len(r.read()), 1024)
            # Mark favorite via PATCH
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/clips/{cid}",
                data=json.dumps({"favorite": True, "tags": "clutch,cs2"}).encode(),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
        finally:
            server.shutdown()
            server.server_close()

        # Test quota cleanup protects favorited clip
        removed = enforce_storage_quota(db, max_storage_gb=0.000001)
        self.assertEqual(len(removed), 0)

    def test_cli_smoke(self) -> None:
        self.assertEqual(cli_main(["doctor"]), 0)
        gsi_dir = self.root / "csgo_cfg"
        self.assertEqual(cli_main(["cs2-gsi-install", "--csgo-cfg-dir", str(gsi_dir)]), 0)
        self.assertTrue((gsi_dir / "gamestate_integration_clipz.cfg").is_file())

    # ------------------------------------------------------------------ v1.2 behaviour

    @unittest.skipUnless(sysinfo.IS_LINUX, "gpu-screen-recorder is Linux-only")
    def test_recorder_pid_must_really_be_gpu_screen_recorder(self) -> None:
        pid_file_path().write_text(str(os.getpid()), encoding="utf-8")
        self.assertIsNone(read_recorder_pid(), "an unrelated live PID must never be signalled")
        pid_file_path().write_text("999999999", encoding="utf-8")
        self.assertIsNone(read_recorder_pid())

        fake = subprocess.Popen(["gpu-screen-recorder", "30"], executable="/bin/sleep")
        try:
            pid_file_path().write_text(str(fake.pid), encoding="utf-8")
            self.assertEqual(read_recorder_pid(), fake.pid)
        finally:
            fake.kill()
            fake.wait()
        self.assertIsNone(read_recorder_pid())

    def test_cs2_ignores_spectated_players_and_enemy_defuses(self) -> None:
        def payload(kills: int = 0, steamid: str = "111", phase: str = "live", bomb: str = "", mvps: int = 0) -> dict:
            return {
                "provider": {"name": "Counter-Strike 2", "steamid": "111"},
                "round": {"phase": phase, **({"bomb": bomb} if bomb else {})},
                "player": {"steamid": steamid, "team": "CT", "state": {"round_kills": kills}, "match_stats": {"mvps": mvps}},
            }

        def clips(*reports: tuple[float, dict]) -> list[tuple[str, str, float, float]]:
            return [(clip.game, clip.trigger, clip.start, clip.end) for _at, clip in self._cs2_clips(*reports)]

        # A spectated player's round never clips, whether Clipz has seen the player's own before or not.
        spectating = (4.0, payload(4, "222")), (9.0, payload(4, "222", "over"))
        self.assertEqual(clips(*spectating), [])
        self.assertEqual(clips((1.0, payload()), *spectating, (12.0, payload(phase="freezetime"))), [])

        # Your own play: 4 kills -> one QuadKill once the round is over.
        own = (9.0, payload()), (10.0, payload(1)), (14.0, payload(4)), (20.0, payload(4, phase="over"))
        self.assertEqual(clips(*own), [("Counter-Strike 2", "QuadKill", 5.0, 19.0)])

        # Defuses: the game tells nobody who did it, but makes them the MVP. An enemy's or teammate's never clips;
        # yours does, once, when the round is over.
        def defuse(mvps: int) -> list[tuple[str, str, float, float]]:
            over = payload(phase="over", bomb="defused", mvps=mvps)
            return clips((1.0, payload(bomb="planted")), (5.0, payload(bomb="defused")), (9.0, over), (10.0, over))

        self.assertEqual(defuse(mvps=0), [])
        self.assertEqual(defuse(mvps=1), [("Counter-Strike 2", "BombDefuse", 0.0, 10.0)])  # defuse at t=5: 5 s either side
        # The MVP of a later round has not defused that bomb.
        later = (30.0, payload(phase="freezetime")), (40.0, payload()), (50.0, payload(phase="over", mvps=1))
        self.assertEqual(clips((1.0, payload()), (5.0, payload(phase="over", bomb="defused")), *later), [])
        # Garbage payload shapes must not raise
        self.assertEqual(CS2GSIAnalyzer().inspect({"provider": [], "player": "x", "round": 3}), [])

    def test_hook_trims_round_clip_to_requested_length(self) -> None:
        cfg = load_config()
        cfg["general"].update(clips_dir=str(self.root / "clips"), notify=False)
        cfg["naming"]["fallback_game_name"] = "Test"
        staged = _make_sample_mp4(self.root / "staged.mp4", duration=12.0, keyint=30)  # keyframe every second
        write_pending_trigger("QuadKill", "Counter-Strike 2", trim_seconds=9.0, trim_tail=2.0)  # [3s, 10s] of 12s
        result = handle_post_save_hook(staged, "replay", cfg, ClipDatabase())
        self.assertEqual(result["trigger"], "QuadKill")
        self.assertAlmostEqual(probe_media(Path(result["filepath"])).duration_sec, 7.0, delta=1.5)
        self.assertEqual(list((self.root / "clips").rglob(".*trim*")), [])

    def test_gsi_install_replaces_legacy_config(self) -> None:
        target = self.root / "cfg"
        target.mkdir()
        legacy = target / "gamestate_integration_cachyclip.cfg"
        legacy.write_text("old", encoding="utf-8")
        out = install_cs2_gsi_config(target, "127.0.0.1", 7421)
        self.assertTrue(out.is_file())
        self.assertFalse(legacy.exists())
        self.assertIn(":7421/gsi", out.read_text(encoding="utf-8"))

    def test_busy_gsi_port_does_not_crash_the_engine(self) -> None:
        import socket

        with socket.socket() as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            cfg = load_config()
            cfg["autoclip"]["gsi_port"] = blocker.getsockname()[1]
            cfg["autoclip"]["log_watchers"] = []
            engine = AutoClipEngine(cfg, on_trigger=lambda _g, _l: None)
            engine.start()
            try:
                status = engine.status()
            finally:
                engine.stop()
        self.assertFalse(status["gsi"]["listening"])
        self.assertIn("Cannot listen", status["gsi"]["error"])

    def test_log_created_after_start_is_read_from_the_top(self) -> None:
        log_file = self.root / "late.log"
        cfg = load_config()
        cfg["autoclip"].update(cooldown_seconds=0, post_event_delay_seconds=0, gsi_enabled=False)
        cfg["autoclip"]["log_watchers"] = [
            {
                "name": "Late",
                "game": "Minecraft",
                "path": str(log_file),
                "enabled": True,
                "rules": [{"label": "Advancement", "pattern": r"made the advancement"}],
            }
        ]
        fired: list[tuple[str, str]] = []
        done = threading.Event()
        engine = AutoClipEngine(cfg, on_trigger=lambda clip: (fired.append((clip.game, clip.trigger)), done.set()))
        self._dont_wait_for_more_plays()
        engine.start()
        try:
            time.sleep(0.8)  # the watcher sees the file missing first
            log_file.write_text("Steve has made the advancement [Stone Age]\n", encoding="utf-8")
            self.assertTrue(done.wait(timeout=4.0))
            status = engine.status()
        finally:
            engine.stop()
        self.assertEqual(fired, [("Minecraft", "Advancement")])
        self.assertEqual(status["watchers"][0]["matches"], 1)
        self.assertEqual(status["last_event"]["label"], "Advancement")

    def test_daemon_lock_and_process_check(self) -> None:
        first, second = daemon.DaemonLock(), daemon.DaemonLock()
        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire(), "only one daemon may run")
        first.release()
        self.assertTrue(second.acquire())
        second.release()

        self.assertIsNone(daemon.read_daemon_pid())
        impostor = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "clipz", "daemon"])
        try:
            daemon.pid_path().write_text(str(impostor.pid), encoding="utf-8")
            self.assertEqual(daemon.read_daemon_pid(), impostor.pid)
            daemon.write_status({"recorder": {"state": "recording"}})
            status = daemon.read_status()
            self.assertEqual(
                status,
                {"pid": impostor.pid, "recorder": {"state": "starting"}},
                "a status file written by another PID must be ignored",
            )
        finally:
            impostor.kill()
            impostor.wait()
        if not sysinfo.IS_WINDOWS:  # Windows can only tell by image name, and the test runner is python.exe too
            daemon.pid_path().write_text(str(os.getpid()), encoding="utf-8")
            self.assertIsNone(daemon.read_daemon_pid(), "a live but unrelated PID is not the daemon")

    def test_status_descriptions(self) -> None:
        from clipz.global_shortcuts import HotkeyState
        from clipz.ui.status import describe_hotkeys, describe_recorder, format_ago, format_duration, format_span, live_report

        cfg = load_config()
        headline, detail, kind = describe_recorder(None, cfg)
        self.assertEqual((headline, kind), ("Off", "off"))
        self.assertIn("last 60 seconds", detail)
        self.assertEqual(describe_recorder(None, cfg, starting=True)[::2], ("Starting", "warn"))

        # What the engine really does counts, not what the settings say by now.
        running = {"pid": 1, "recorder": {"state": "recording", "running": True, "replay_seconds": 120}, "autoclip": {}}
        headline, detail, kind = describe_recorder(running, cfg)
        self.assertEqual((headline, kind), ("Ready", "ok"))
        self.assertIn("last 2 minutes", detail)
        running["recorder"]["state"] = "waiting_for_game"
        self.assertEqual(describe_recorder(running, cfg)[::2], ("Waiting for a game", "warn"))
        self.assertEqual(describe_recorder({**running, "stale": True}, cfg)[::2], ("Not responding", "error"))
        running["recorder"].update(state="error", error="boom\nGPU permission denied")
        self.assertEqual(describe_recorder(running, cfg), ("Recorder error", "GPU permission denied", "error"))

        works, taken = HotkeyState("active"), HotkeyState("conflict", "KWin already uses Meta+L")
        self.assertEqual(describe_hotkeys(False, "", {"save_clip": works})[::2], ("Only in Clipz", "off"))
        self.assertEqual(describe_hotkeys(True, "", {})[::2], ("None set", "off"))
        headline, detail, kind = describe_hotkeys(True, "", {"save_clip": works, "bookmark": HotkeyState("inapp")})
        self.assertEqual((headline, kind), ("Work in games", "ok"))
        self.assertIn("1 hotkey ", detail)
        headline, detail, kind = describe_hotkeys(True, "", {"save_clip": works, "save_30s": works, "bookmark": taken})
        self.assertEqual((headline, kind), ("Partly working", "warn"))
        self.assertIn("2 work in games, 1 need", detail)
        self.assertEqual(describe_hotkeys(True, "", {"bookmark": taken}), ("Unavailable", taken.detail, "error"))

        report = live_report(running, cfg, ["hotkeys off"])
        self.assertIn("GPU permission denied", report)
        self.assertIn("hotkeys off", report)
        self.assertIn("Not running", live_report(None, cfg, []))
        self.assertEqual(format_ago(100.0, now=100.0), "just now")
        self.assertEqual(format_ago(0.0, now=60.0), "1 minute ago")
        self.assertEqual(format_ago(0.0, now=7300.0), "2 hours ago")
        self.assertEqual([format_span(seconds) for seconds in (1, 90, 120)], ["1 second", "90 seconds", "2 minutes"])
        self.assertEqual(format_duration(62.4), "1:02")
        self.assertEqual(format_duration(3725), "1:02:05")

    @unittest.skipUnless(sysinfo.IS_LINUX, "XDG autostart is Linux-only")
    def test_autostart_entry(self) -> None:
        self.assertFalse(autostart.is_enabled())
        autostart.set_enabled(True)
        entry = autostart.autostart_path().read_text(encoding="utf-8")
        self.assertTrue(autostart.is_enabled())
        self.assertIn("--background", entry)
        self.assertIn("Type=Application", entry)
        self.assertEqual(autostart._exec_quote("/opt/my app/clipz"), '"/opt/my app/clipz"')
        autostart.set_enabled(False)
        self.assertFalse(autostart.is_enabled())

    def test_legacy_staging_dir_is_migrated(self) -> None:
        cfg_file = self.root / "legacy.toml"
        cfg_file.write_text('[general]\nstaging_dir = "~/.cache/cachyclip/staging"\n', encoding="utf-8")
        cfg = load_config(cfg_file)
        expected = DEFAULT_CONFIG["general"]["staging_dir"]  # platform-specific default
        self.assertEqual(cfg["general"]["staging_dir"], expected)
        self.assertIn(expected, cfg_file.read_text(encoding="utf-8"))
        self.assertTrue(cfg["general"]["autostart_replay"])

    def test_hotkey_safety_rules(self) -> None:
        from clipz.global_shortcuts import global_shortcut_problem, global_shortcut_warning

        for bare in ("Backspace", "\\", "A", "Shift+A", "Space"):
            self.assertIsNotNone(global_shortcut_problem(bare), bare)
        for fine in ("Alt+F10", "F9", "Ctrl+Alt+S", "Meta+F", "Print", "Shift+F5", ""):
            self.assertIsNone(global_shortcut_problem(fine), fine)
        self.assertIsNotNone(global_shortcut_problem("Ctrl+K, Ctrl+S"))
        self.assertIsNotNone(global_shortcut_warning("Ctrl+B"))
        # Function keys need fn on a Mac, which is worth a word there.
        self.assertIsNone(global_shortcut_warning("Meta+Alt+S" if sysinfo.IS_MACOS else "Alt+F10"))
        self.assertIsNone(global_shortcut_warning("Backspace"))

    # ------------------------------------------------------------------ the desktop app

    @contextlib.contextmanager
    def _desktop_app(self) -> Iterator[Any]:
        """The real window over a small library of real files. Everything it reads or writes is in this test's folders."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        for name in ("DBUS_SESSION_BUS_ADDRESS", "CLIPZ_CONFIG", "CACHYCLIP_CONFIG"):
            os.environ.pop(name, None)  # never touch the real desktop's shortcuts or somebody's own settings
        try:
            from PyQt6 import QtCore, QtGui, QtWidgets
            from PyQt6.QtTest import QTest

            from clipz.gui import _apply_palette
            from clipz.theme import build_stylesheet
            from clipz.ui.assets import ensure_assets
            from clipz.ui.window import ClipzWindow
        except ImportError as exc:
            self.skipTest(f"PyQt6 unavailable: {exc}")

        cfg = load_config()
        cfg["general"].update(autostart_replay=False, clips_dir=str(self.root / "clips"))
        cfg["autoclip"]["auto_install_game_configs"] = False  # never write into real game folders
        cfg["shortcuts"]["global_enabled"] = False
        save_config(cfg)
        recording = _make_sample_mp4(self.root / "recording.mp4", duration=3.0, keyint=30)
        db, now = ClipDatabase(), time.time()
        for game, trigger, age in (
            ("Counter-Strike 2", "Ace", 60),
            ("Counter-Strike 2", "TripleKill", 120),
            ("Counter-Strike 2", "Manual", 180),
            ("Minecraft", "Manual", 3 * 86400),
        ):
            folder = game.replace(" ", "_")
            stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(now - age))
            clip = self.root / "clips" / folder / f"{folder}_{trigger}_{stamp}.mp4"
            clip.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(recording, clip)
            db.add_clip(
                clip, game, trigger, duration_sec=3.0, size_bytes=clip.stat().st_size, width=640, height=360, fps=30.0,
                audio_tracks=2, created_at=now - age,
            )  # fmt: skip

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app.setStyle("Fusion")
        _apply_palette(app, QtGui)
        app.setStyleSheet(build_stylesheet(ensure_assets()))
        # Where the size of the window is remembered. Without this it can be the folder of an earlier test.
        QtCore.QSettings.setPath(QtCore.QSettings.Format.NativeFormat, QtCore.QSettings.Scope.UserScope, str(self.root / "config"))
        window = ClipzWindow(QtGui.QIcon())
        try:
            window.resize(1360, 860)
            window.show()
            window.activateWindow()
            QTest.qWait(50)
            yield window
        finally:  # and not a cleanup, which would only run when the folders and variables above are gone
            with patch.object(QtWidgets.QApplication, "quit"):
                window._quit_app()
            window.deleteLater()
            QTest.qWait(20)

    def _wait_for(self, found: Callable[[], Any], what: str, seconds: float = 60.0) -> None:
        """Let the window work until `found` says yes. It is generous, because a test machine can be slow."""
        from PyQt6.QtTest import QTest

        until = time.monotonic() + seconds
        while not found():
            if time.monotonic() > until:
                self.fail(f"waited {seconds:.0f} seconds for {what}")
            QTest.qWait(20)

    def _wait_until_unused(self, window: Any) -> None:
        """Windows can't move or delete a file that is open, and ffmpeg may still be making pictures of the clip."""
        if sysinfo.IS_WINDOWS:
            editor = window.editor_page
            busy = lambda: editor._film_soon.isActive() or editor._workers or window.art._queued  # noqa: E731
            self._wait_for(lambda: not busy(), "the pictures of the clips")

    def test_desktop_app_smoke(self) -> None:
        """What people do most: look around, find a clip, watch it, keep it, name it, and delete the bad ones."""
        with self._desktop_app() as window:
            from PyQt6 import QtCore, QtWidgets
            from PyQt6.QtTest import QTest

            Key, left = QtCore.Qt.Key, QtCore.Qt.MouseButton.LeftButton
            page, editor, db = window.library_page, window.editor_page, window.db
            rail, search, grid = window.shell.rail, window.shell.strip.search, page.browse.grid
            ace, triple, saved, mined = (int(clip["id"]) for clip in db.list_clips())  # newest first

            def shown() -> list[int]:
                """The clips on the page, from top to bottom."""
                return [int(row["id"]) for row in grid.model_.rows if isinstance(row, dict)]

            def click(clip_id: int, button: str = "") -> None:
                """A real click on a clip's picture, or on one of the buttons on it."""
                index = grid.model_.index(grid.model_.row_of(clip_id))
                self.assertTrue(index.isValid(), "the clip isn't on this page")
                grid.scrollTo(index)
                card = grid.visualRect(index)
                spot = grid.delegate.tools(card)[button] if button else grid.delegate.art_rect(card)
                QTest.mouseClick(grid.viewport(), left, pos=spot.center())

            # Home: the best play of the last session is the big one, and the rail has your games.
            self.assertIs(window.stack.currentWidget(), page)
            self.assertEqual(page.place, "home")
            title = page.home.last.title  # shortened where the letters are wider, and then the tooltip has all of it
            self.assertIn("Counter-Strike 2", title.toolTip() or title.text())
            self.assertEqual(int(page.home.last.feature.clip()["id"]), ace)
            self.assertEqual([tile.name for tile in rail._tiles], ["Counter-Strike 2", "Minecraft"])

            rail.items["clips"].click()
            self.assertEqual(shown(), [ace, triple, saved, mined])
            rail._tiles[1].click()
            self.assertEqual((page.place, shown()), ("game:Minecraft", [mined]))

            # Searching starts by itself while you type, and Esc goes back to where you were.
            QTest.keyClicks(search, "ace")
            self._wait_for(lambda: page.place == "search", "the search")
            self.assertEqual(shown(), [ace])
            QTest.keyClick(search, Key.Key_Escape)
            self.assertEqual((page.place, search.text(), shown()), ("game:Minecraft", "", [mined]))

            # A click opens the clip and plays it, and leaving stops it.
            rail.items["clips"].click()
            click(triple)
            self.assertIs(window.stack.currentWidget(), editor)
            self.assertEqual(int(editor.current_clip()["id"]), triple)
            self.assertEqual(editor.title.text(), "Triple kill")
            self.assertGreater(db.get_clip(triple)["viewed_at"], 0.0, "it still counts as new")
            editor.favorite_button.click()
            self.assertTrue(db.get_clip(triple)["favorite"])
            QTest.keyClick(editor, Key.Key_Escape)
            self.assertIs(window.stack.currentWidget(), page)
            self.assertFalse(editor.is_playing())

            rail.items["favorites"].click()
            self.assertEqual(shown(), [triple])
            click(triple, "star")
            self.assertEqual(shown(), [])
            self.assertFalse(db.get_clip(triple)["favorite"])

            # Typing a name is not cutting: the editor's keys are letters too.
            rail.items["clips"].click()
            click(triple)
            editor.open_tool("details")
            details = editor.details_panel
            before = Path(db.get_clip(triple)["filepath"])
            self._wait_until_unused(window)
            details.name.setFocus()
            details.name.selectAll()
            QTest.keyClicks(details.name, "Three in smoke")
            QTest.keyClick(details.name, Key.Key_Return)
            after = Path(db.get_clip(triple)["filepath"])
            self.assertEqual((after.parent, after.name), (before.parent, "Three_in_smoke.mp4"))
            self.assertTrue(after.is_file())
            self.assertFalse(before.exists())
            self.assertEqual(editor.title.text(), "Three in smoke")
            self.assertTrue(editor.desk.edit.untouched())

            # Deleting asks first, with the safe answer chosen. Once from the player, once from the library.
            asked, answer = [], ""

            def reply(box: QtWidgets.QMessageBox) -> int:
                asked.append((box.text(), box.defaultButton().text()))
                next(button for button in box.buttons() if button.text() == answer).click()
                return 0

            with patch.object(QtWidgets.QMessageBox, "exec", reply):
                delete = next(button for button in details.findChildren(QtWidgets.QPushButton) if button.text() == "Delete clip")
                self._wait_until_unused(window)
                answer = "Keep it"
                delete.click()
                self.assertTrue(after.is_file())
                self.assertIs(window.stack.currentWidget(), editor)
                answer = "Delete clip"
                delete.click()
                self.assertFalse(after.exists())
                self.assertIsNone(db.get_clip(triple))
                self.assertIsNone(editor.current_clip())
                self.assertIs(window.stack.currentWidget(), page)
                self.assertEqual(shown(), [ace, saved, mined])

                gone = Path(db.get_clip(mined)["filepath"])
                grid.setCurrentIndex(grid.model_.index(grid.model_.row_of(mined)))
                self._wait_until_unused(window)
                QTest.keyClick(grid, Key.Key_Delete)
                self.assertFalse(gone.exists())
                self.assertEqual(shown(), [ace, saved])
                self.assertEqual([tile.name for tile in rail._tiles], ["Counter-Strike 2"])
            self.assertIn("Three in smoke", asked[0][0])
            self.assertEqual([default for _text, default in asked], ["Keep it"] * 3)

            # Closing the window leaves Clipz in the tray, or quits it where there is none.
            with patch.object(QtWidgets.QApplication, "quit") as left_for_good:
                window.close()
            self.assertFalse(window.isVisible())
            self.assertEqual(left_for_good.called, window.tray is None)

    def test_desktop_app_settings(self) -> None:
        with self._desktop_app() as window:
            page = window.settings_page
            window.shell.rail.settings.click()
            self.assertIs(window.stack.currentWidget(), page)

            # Only looking at the settings changes nothing, or every save would restart the recorder.
            same = page.collect()
            for section in ("general", "recorder", "autoclip", "overlay", "shortcuts", "ui"):
                self.assertEqual(same[section], window.cfg[section], section)
            self.assertFalse(page.is_dirty())
            self.assertFalse(page.footer.isVisible())

            def control(section: str, key: str) -> Any:
                return next(bound.widget for bound in page._bindings if (bound.section, bound.key) == (section, key))

            fps, closing = control("recorder", "fps"), control("general", "close_to_tray")
            self.assertEqual((fps.value(), closing.isChecked()), (60, True))
            fps.setValue(90)
            closing.click()
            self.assertTrue(page.footer.isVisible(), "nothing says that there is something to save")
            page.revert_button.click()
            self.assertEqual((fps.value(), closing.isChecked()), (60, True))
            self.assertFalse(page.footer.isVisible())
            self.assertEqual(load_config()["recorder"]["fps"], 60)

            with patch("clipz.ui.window.autostart.set_enabled") as at_login:  # it belongs to the computer, not to this test
                fps.setValue(90)
                closing.click()
                page.s_login.setChecked(True)
                page.save_button.click()
                at_login.assert_called_once_with(True)
            stored = load_config()
            self.assertEqual((stored["recorder"]["fps"], stored["general"]["close_to_tray"]), (90, False))
            self.assertFalse(page.footer.isVisible())
            self.assertIn("90 fps", window.shell.strip.quality.text())

            # One key for two things is refused, and nothing is saved.
            page._shortcut_rows["save_30s"].set_sequence(stored["shortcuts"]["save_clip"])
            fps.setValue(120)
            with patch.object(window, "_warn") as warned:
                page.save_button.click()
            self.assertIn("share a hotkey", warned.call_args.args[0])
            self.assertEqual(load_config()["recorder"]["fps"], 90)
            self.assertTrue(page.is_dirty())

    # ------------------------------------------------------------------ v2.0: game detection, ffmpeg backend, Windows

    def _fake_steam_library(self, name: str = "lib") -> Path:
        """A Steam library with Counter-Strike installed (manifest + game folder)."""
        steamapps = self.root / name / "steamapps"
        (steamapps / "common" / "Counter-Strike Global Offensive" / "game" / "csgo" / "cfg").mkdir(parents=True)
        (steamapps / "appmanifest_730.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"730"\n\t"name"\t\t"Counter-Strike 2"\n'
            '\t"installdir"\t\t"Counter-Strike Global Offensive"\n}\n',
            encoding="utf-8",
        )
        return steamapps

    def test_games_are_detected_and_configured_automatically(self) -> None:
        library = self._fake_steam_library()
        (library / "appmanifest_570.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"570"\n\t"name"\t\t"Dota 2"\n\t"installdir"\t\t"dota 2 beta"\n}\n',
            encoding="utf-8",
        )
        (library / "common" / "dota 2 beta" / "game" / "dota").mkdir(parents=True)  # no cfg folder yet
        cfg = load_config()
        cfg["autoclip"]["gsi_port"] = 7555
        apps = steam_apps(library_dirs=[library])
        self.assertEqual({a.app_id for a in apps}, {"730", "570"})

        with patch("clipz.integrations.steam_apps", return_value=apps), patch("clipz.integrations.epic_games", return_value=[]):
            states = {s.integration.key: s for s in integrations.detect(cfg)}
            self.assertEqual((states["cs2"].state, states["dota2"].state), ("missing", "missing"))

            written = integrations.ensure_all(cfg)
            self.assertEqual({s.integration.key for s, _p in written}, {"cs2", "dota2"})
            cs2_cfg = library / "common" / "Counter-Strike Global Offensive" / "game" / "csgo" / "cfg" / integrations.FILENAME
            dota_cfg = library / "common" / "dota 2 beta" / "game" / "dota" / "cfg" / "gamestate_integration" / integrations.FILENAME
            self.assertIn(":7555/gsi", cs2_cfg.read_text(encoding="utf-8"))
            self.assertIn('"hero" "1"', dota_cfg.read_text(encoding="utf-8"))
            self.assertEqual({s.name: s.state for s in integrations.detect(cfg) if s.found}, {"Counter-Strike 2": "installed", "Dota 2": "installed"})
            self.assertEqual(integrations.ensure_all(cfg), [], "nothing to do once everything is set up")

            # A changed port makes the config outdated; it is repaired, and a legacy duplicate is removed.
            legacy = cs2_cfg.with_name("gamestate_integration_cachyclip.cfg")
            legacy.write_text("old", encoding="utf-8")
            cfg["autoclip"]["gsi_port"] = 7666
            self.assertEqual({s.integration.key: s.state for s in integrations.detect(cfg)}["cs2"], "outdated")
            integrations.ensure_all(cfg)
            self.assertIn(":7666/gsi", cs2_cfg.read_text(encoding="utf-8"))
            self.assertFalse(legacy.exists())

        # No games installed -> nothing is touched and nothing is created.
        with patch("clipz.integrations.steam_apps", return_value=[]), patch("clipz.integrations.epic_games", return_value=[]):
            bare = load_config()
            bare["autoclip"]["cs2_gsi_config_dir"] = ""  # no manual fallback folder either
            self.assertTrue(all(s.state == "not_installed" for s in integrations.detect(bare)))
            self.assertEqual(integrations.ensure_all(bare), [])

    def test_steam_libraries_extra_folders_and_exe_ownership(self) -> None:
        library = self._fake_steam_library("far-away")
        apps = steam_apps(extra=[str(library.parent)])  # a folder without the 'steamapps' suffix is accepted
        self.assertIn("730", {a.app_id for a in apps})
        app = next(a for a in apps if a.app_id == "730")
        exe = str(app.path / "game" / "bin" / "cs2.exe")
        with patch("clipz.detector.steam_apps", return_value=[app]):
            self.assertEqual(_steam_app_for_path(exe).app_id, "730")
            self.assertIsNone(_steam_app_for_path(str(self.root / "elsewhere" / "game.exe")))
            self.assertIsNone(_steam_app_for_path(str(app.path) + "-other" + os.sep + "x.exe"), "prefix match must respect folder boundaries")

    def test_sysinfo_process_helpers(self) -> None:
        self.assertTrue(sysinfo.pid_exists(os.getpid()))
        self.assertFalse(sysinfo.pid_exists(2_000_000_000))
        self.assertIn(os.getpid(), sysinfo.list_pids())
        self.assertIn("python", Path(sysinfo.process_image_path(os.getpid())).name.lower())
        self.assertIsNone(sysinfo.process_argv(2_000_000_000))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.assertTrue(sysinfo.pid_exists(child.pid))
            self.assertTrue(sysinfo.terminate_process(child.pid, force=True))
            child.wait(timeout=10)
            self.assertFalse(sysinfo.pid_exists(child.pid))
        finally:
            if child.poll() is None:
                child.kill()

    def test_daemon_stop_request_and_pid_file(self) -> None:
        lock = daemon.DaemonLock()
        self.assertTrue(lock.acquire())
        self.assertEqual(daemon.pid_path().read_text(encoding="utf-8"), str(os.getpid()))
        self.assertFalse(daemon.stop_requested())
        daemon.stop_path().write_text("stop", encoding="utf-8")
        self.assertTrue(daemon.stop_requested())
        lock.release()
        self.assertFalse(daemon.pid_path().exists(), "the PID file goes away with the lock")
        again = daemon.DaemonLock()
        self.assertTrue(again.acquire())
        self.assertFalse(daemon.stop_requested(), "a stale stop request must not kill a freshly started daemon")
        again.release()

    def test_ffmpeg_command_builder_and_hotkey_mapping(self) -> None:
        from clipz.ffbuffer import SEGMENT_SECONDS, build_ffmpeg_buffer_command
        from clipz.global_shortcuts import windows_hotkey

        cfg = load_config()
        cfg["recorder"].update(replay_seconds=60, fps=30, resolution="1280x720", audio_tracks=[], quality="12000")
        cfg["recorder"]["ffmpeg_input"] = "-re -f lavfi -i testsrc=size=640x360:rate=30"
        cmd = build_ffmpeg_buffer_command(cfg, self.root / "buf", "custom", "libx264")
        text = " ".join(cmd)
        self.assertIn("-f lavfi -i testsrc", text)
        self.assertIn("scale=1280:720", text)
        self.assertIn("-b:v 12000k", text)
        self.assertIn(f"-segment_time {SEGMENT_SECONDS}", text)
        self.assertIn(f"-segment_wrap {60 // SEGMENT_SECONDS + 3}", text)
        self.assertIn("seg_%03d.ts", text)

        self.assertEqual(windows_hotkey("Ctrl+Alt+Shift+F12"), (7, 0x7B))
        self.assertEqual(windows_hotkey("Alt+F10"), (1, 0x79))
        self.assertEqual(windows_hotkey("Meta+A"), (8, 0x41))
        self.assertEqual(windows_hotkey("Ctrl+,"), (2, 0xBC))
        self.assertEqual(windows_hotkey("Ctrl+Alt+Del"), (3, 0x2E))
        self.assertIsNone(windows_hotkey("Ctrl+K, Ctrl+S"))

    def test_control_channel_requires_the_token(self) -> None:
        import socket as socket_module

        from clipz.ffbuffer import ControlServer, control_available, control_file, send_control

        self.assertIsNone(send_control({"cmd": "ping"}), "no daemon, no answer")
        server = ControlServer(lambda request: {"ok": True, "echo": request.get("value")})
        server.start()
        try:
            self.assertTrue(control_available())
            self.assertEqual(send_control({"cmd": "x", "value": 41})["echo"], 41)
            port = int(json.loads(control_file().read_text(encoding="utf-8"))["port"])
            with socket_module.create_connection(("127.0.0.1", port), timeout=3) as conn:
                conn.sendall(b'{"cmd": "ping", "token": "wrong"}\n')
                reply = json.loads(conn.makefile("rb").readline())
            self.assertEqual(reply, {"ok": False, "error": "unauthorized"})
        finally:
            server.stop()
        self.assertFalse(control_file().exists())

    def _ffmpeg_test_config(self, **recorder: object) -> dict:
        cfg = load_config()
        cfg["general"].update(clips_dir=str(self.root / "clips"), staging_dir=str(self.root / "staging"), notify=False)
        cfg["recorder"].update(
            backend="ffmpeg", replay_seconds=6, fps=30, audio_tracks=[],
            ffmpeg_input="-re -f lavfi -i testsrc=size=320x180:rate=30", ffmpeg_encoder="libx264", **recorder,
        )
        cfg["autoclip"]["log_watchers"] = []
        return cfg

    def test_ffmpeg_replay_buffer_saves_and_records(self) -> None:
        from clipz.ffbuffer import FFmpegReplayBuffer

        buffer = FFmpegReplayBuffer(self._ffmpeg_test_config())
        buffer.start()
        try:
            time.sleep(9)  # longer than the 6 s ring, so it has wrapped around
            self.assertLessEqual(len(buffer._segments()), 6 // 2 + 3 + 1)
            clip = buffer.save(3)
            self.assertTrue(clip.is_file())
            self.assertAlmostEqual(probe_media(clip).duration_sec, 5.0, delta=3.5)
            self.assertIsNone(buffer.toggle_recording())
            time.sleep(3)
            recording = buffer.toggle_recording()
            self.assertIsNotNone(recording)
            self.assertGreater(probe_media(recording).duration_sec, 1.5)
        finally:
            buffer.stop()
        self.assertFalse(buffer.is_running())
        with self.assertRaises(RuntimeError):
            buffer.save(3)

    def test_daemon_runs_end_to_end_on_the_ffmpeg_backend(self) -> None:
        cfg = self._ffmpeg_test_config()
        cfg["autoclip"].update(gsi_enabled=False, auto_install_game_configs=False)
        save_config(cfg)
        process = daemon.spawn_daemon()
        try:
            deadline = time.time() + 40
            status = None
            while time.time() < deadline:
                status = daemon.read_status()
                if status and status.get("recorder", {}).get("state") == "recording":
                    break
                time.sleep(0.5)
            self.assertEqual((status or {}).get("recorder", {}).get("state"), "recording", daemon.status_path())
            time.sleep(5)
            self.assertTrue(trigger_save_clip(trigger="E2E", seconds=3))
            deadline = time.time() + 30
            clips: list[Path] = []
            while time.time() < deadline and not clips:
                clips = list((self.root / "clips").rglob("*E2E*.mp4"))
                time.sleep(0.5)
            self.assertTrue(clips, "the clip must appear in the library folder, named after its trigger")
            self.assertTrue(daemon.stop_daemon(timeout=20), "the stop request must shut the daemon down")
            self.assertIsNone(daemon.read_daemon_pid())
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)

    # ------------------------------------------------------------------ Windows-only behaviour

    @unittest.skipUnless(sysinfo.IS_WINDOWS, "Windows only")
    def test_windows_autostart_registry_entry(self) -> None:
        import winreg

        autostart.set_enabled(False)
        self.assertFalse(autostart.is_enabled())
        try:
            autostart.set_enabled(True)
            self.assertTrue(autostart.is_enabled())
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart._RUN_KEY) as key:
                value = winreg.QueryValueEx(key, autostart._RUN_VALUE)[0]
            self.assertIn("--background", value)
        finally:
            autostart.set_enabled(False)
        self.assertFalse(autostart.is_enabled())

    @unittest.skipUnless(sysinfo.IS_WINDOWS, "Windows only")
    def test_windows_focus_and_game_detection_do_not_crash(self) -> None:
        from clipz.detector import detect_active_context

        focus = sysinfo.foreground_window()
        self.assertTrue(focus is None or (isinstance(focus[0], int) and isinstance(focus[1], str)))
        context = detect_active_context(load_config())
        self.assertIsInstance(context.game_name, str)

    @unittest.skipUnless(sysinfo.IS_WINDOWS, "Windows only")
    def test_windows_hotkeys_register_conflict_and_fire(self) -> None:
        import ctypes

        from PyQt6 import QtCore

        from clipz.global_shortcuts import GlobalHotkeys, WindowsHotkeyBackend

        app = QtCore.QCoreApplication.instance() or QtCore.QCoreApplication([])
        hotkeys = GlobalHotkeys()
        fired: list[str] = []
        hotkeys.activated.connect(fired.append)
        hotkeys.apply(True, {"save_clip": "Ctrl+Alt+Shift+F11", "screenshot": "Backspace"})
        try:
            self.assertEqual(hotkeys.backend, "Windows")
            self.assertEqual(hotkeys.states["save_clip"].status, "active", hotkeys.states)
            self.assertEqual(hotkeys.states["screenshot"].status, "inapp", "bare keys are never system-wide")

            # The same combination is already taken, so a second owner must be told about the conflict.
            rival = WindowsHotkeyBackend().apply({"bookmark": ("Drop bookmark", "Ctrl+Alt+Shift+F11")})
            self.assertEqual(rival["bookmark"].status, "conflict")

            # Press the keys for real: Windows delivers WM_HOTKEY to our message-loop thread.
            user32 = ctypes.WinDLL("user32")
            keys = [0x11, 0x12, 0x10, 0x7A]  # Ctrl, Alt, Shift, F11
            for vk in keys:
                user32.keybd_event(vk, 0, 0, 0)
            for vk in reversed(keys):
                user32.keybd_event(vk, 0, 2, 0)
            deadline = time.time() + 5
            while time.time() < deadline and not fired:
                app.processEvents()
                time.sleep(0.05)
            self.assertEqual(fired, ["save_clip"])
        finally:
            hotkeys.apply(False, {})
            hotkeys.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
