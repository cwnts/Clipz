"""Comprehensive unit and real-ffmpeg integration test suite for Clipz."""

from __future__ import annotations

import datetime as dt
import json
import os
import struct
import subprocess
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.request
from pathlib import Path

from clipz.autoclip import (
    AutoClipEngine,
    CS2GSIAnalyzer,
    CooldownGate,
    Dota2GSIAnalyzer,
    LogRuleMatcher,
    calculate_pcm16_rms_db,
    generate_cs2_gsi_config,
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
from clipz.detector import detect_running_steam_game, lookup_steam_app_name
from clipz.global_shortcuts import portal_trigger
from clipz.namer import build_clip_path, move_and_name_clip, sanitize_segment
from clipz.overlay import read_auto_clip_event, write_auto_clip_event
from clipz.recorder import build_gsr_command, handle_post_save_hook, write_pending_trigger
from clipz.tools import (
    compress_for_target_size,
    enforce_storage_quota,
    export_gif,
    probe_media,
    process_audio_tracks,
    trim_clip,
)
from clipz.webui import create_ui_server


def _make_sample_mp4(dest: Path, duration: float = 4.0) -> Path:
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
        self._tmp = tempfile.TemporaryDirectory(prefix="clipz_test_")
        self.root = Path(self._tmp.name)
        self._old_env = dict(os.environ)
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")
        os.environ["XDG_CACHE_HOME"] = str(self.root / "cache")
        os.environ["XDG_RUNTIME_DIR"] = str(self.root / "run")

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._old_env)
        self._tmp.cleanup()

    def test_toml_config_roundtrip(self) -> None:
        serialized = dumps_toml(DEFAULT_CONFIG)
        parsed = tomllib.loads(serialized)
        self.assertEqual(parsed["recorder"]["fps"], 60)
        self.assertEqual(parsed["recorder"]["audio_tracks"], ["default_output", "default_input"])
        self.assertEqual(parsed["shortcuts"]["save_clip"], "Alt+F10")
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

    def test_autoclip_analyzers_and_audio_rms(self) -> None:
        cs2 = CS2GSIAnalyzer(min_multikill=3)
        self.assertIsNone(cs2.inspect({"player": {"state": {"round_kills": 2}}}))
        ev = cs2.inspect({"provider": {"name": "Counter-Strike 2"}, "player": {"state": {"round_kills": 3}}})
        self.assertEqual(ev, ("Counter-Strike 2", "TripleKill"))
        # Duplicate 3k payload shouldn't re-trigger
        self.assertIsNone(cs2.inspect({"provider": {"name": "Counter-Strike 2"}, "player": {"state": {"round_kills": 3}}}))
        ev5 = cs2.inspect({"provider": {"name": "Counter-Strike 2"}, "player": {"state": {"round_kills": 5}}})
        self.assertEqual(ev5, ("Counter-Strike 2", "Ace"))

        dota = Dota2GSIAnalyzer()
        self.assertEqual(dota.inspect({"player": {"kill_streak": 3}}), ("Dota 2", "KillingSpree"))
        configured_dota = Dota2GSIAnalyzer(min_kill_streak=4)
        self.assertIsNone(configured_dota.inspect({"player": {"kill_streak": 3}}))
        self.assertEqual(
            configured_dota.inspect({"player": {"kill_streak": 4}}),
            ("Dota 2", "Dominating"),
        )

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

        def on_trig(game: str, label: str) -> None:
            fired.append((game, label))
            if len(fired) >= 2:
                done.set()

        engine = AutoClipEngine(cfg, on_trigger=on_trig)
        engine.start()
        try:
            time.sleep(0.3)
            # 1. Trigger via GSI HTTP POST
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/gsi",
                data=json.dumps({"provider": {"name": "Counter-Strike 2"}, "player": {"state": {"round_kills": 4}}}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)

            # 2. Trigger via appended log line
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write("[21:10:00] Player has made the advancement [Cover Me with Diamonds]\n")
            done.wait(timeout=3.0)
        finally:
            engine.stop()

        self.assertIn(("Counter-Strike 2", "QuadKill"), fired)
        self.assertIn(("Minecraft", "Advancement"), fired)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
