"""The parts of the engine that every system shares: packaged builds, game names, long recordings, plain wording."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest import mock

from clipz import autoclip, autostart, catalog, cli, daemon, detector, doctor, ffbuffer, integrations, moments, recorder, sysinfo
from clipz.config import load_config, save_config
from clipz.db import ClipDatabase
from clipz.games_live import GameProfile, profile_of, rocketleague, screen, settings_for
from clipz.games_live.base import Play, RunningGame, Source
from clipz.moments import ClipRequest
from clipz.tools import probe_media

ROOT = Path(__file__).resolve().parent.parent
HAS_FFMPEG = shutil.which("ffmpeg") is not None


class EngineTest(unittest.TestCase):
    """A test with folders of its own, so that nothing touches the settings, clips or recorder of whoever runs it."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="clipz_engine_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        own = {f"XDG_{name}": str(self.root / name.lower()) for name in ("CONFIG_HOME", "DATA_HOME", "CACHE_HOME", "RUNTIME_DIR")}
        environment = mock.patch.dict(os.environ, own)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("APPIMAGE", "APPDIR", "CLIPZ_CONFIG", "CACHYCLIP_CONFIG"):
            os.environ.pop(name, None)
        self._keep_away_from_real_games()

    def _keep_away_from_real_games(self) -> None:
        """Whatever a test does, it never sets up a game that is really installed on this computer."""
        really_install = integrations.install

        def install(status: integrations.IntegrationStatus, *where: object) -> Path:
            folder = status.install_path
            self.assertTrue(folder and folder.resolve().is_relative_to(self.root), f"{folder} is a real game")
            return really_install(status, *where)

        self.enterContext(mock.patch.object(integrations, "install", install))
        self.enterContext(mock.patch.object(rocketleague, "user_folders", return_value=[]))

    def config(self, **recorder_settings: object) -> dict:
        cfg = load_config()
        cfg["general"].update(clips_dir=str(self.root / "clips"), staging_dir=str(self.root / "staging"), notify=False)
        cfg["recorder"].update(
            backend="ffmpeg", replay_seconds=6, fps=30, audio_tracks=[], ffmpeg_encoder="libx264",
            ffmpeg_input="-re -f lavfi -i testsrc=size=320x180:rate=30",
        )  # fmt: skip
        cfg["recorder"].update(recorder_settings)
        cfg["autoclip"].update(gsi_enabled=False, log_watchers=[])
        cfg["autoclip"].update(auto_install_game_configs=False, cs2_gsi_config_dir="")  # the usual folder is a real one
        return cfg

    def pretend_packaged(self, program: Path, **environment: str) -> None:
        program.parent.mkdir(parents=True, exist_ok=True)
        program.touch(mode=0o755)
        for patch in (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "executable", str(program)),
            mock.patch.dict(os.environ, environment),
        ):
            patch.start()
            self.addCleanup(patch.stop)


class PackagedBuilds(EngineTest):
    def test_appimage_is_started_through_its_file_not_its_mount(self) -> None:
        mount = self.root / ".mount_Clipz" / "usr" / "lib" / "clipz"
        file = "/home/someone/My Apps/Clipz.AppImage"
        self.pretend_packaged(mount / "Clipz", APPIMAGE=file, APPDIR=str(self.root / ".mount_Clipz"))
        with mock.patch.object(sysinfo, "IS_LINUX", True):
            self.assertEqual(daemon.daemon_command(), [file, "daemon", "--no-ui"])
            self.assertEqual(autostart.launch_command(), [file, "--background"])

    @unittest.skipUnless(sysinfo.IS_LINUX, "XDG autostart is Linux-only")
    def test_login_entry_points_to_the_appimage_file(self) -> None:
        self.pretend_packaged(self.root / "mount" / "Clipz", APPIMAGE="/home/someone/My Apps/Clipz.AppImage")
        autostart.set_enabled(True)
        entry = autostart.autostart_path().read_text(encoding="utf-8")
        self.assertIn('Exec="/home/someone/My Apps/Clipz.AppImage" --background\n', entry)

    def test_variables_of_another_appimage_are_ignored(self) -> None:
        other = {"APPIMAGE": "/home/someone/Terminal.AppImage", "APPDIR": str(self.root / ".mount_Terminal")}
        with mock.patch.object(sysinfo, "IS_LINUX", True):
            with mock.patch.dict(os.environ, other):  # Clipz run from source inside a terminal that is an AppImage
                self.assertEqual(sysinfo.appimage_path(), "")
                self.assertEqual(daemon.daemon_command()[1:], ["-m", "clipz", "daemon", "--no-ui"])
            self.pretend_packaged(self.root / "opt" / "clipz" / "Clipz", **other)  # an installed Clipz started from there
            self.assertEqual(sysinfo.appimage_path(), "")
            self.assertEqual(autostart.launch_command(), [str(self.root / "opt" / "clipz" / "Clipz"), "--background"])

    def test_packaged_app_starts_the_program_next_to_it(self) -> None:
        folder = self.root / "Clipz.app" / "Contents" / "MacOS"
        name = "clipz-cli.exe" if sysinfo.IS_WINDOWS else "clipz-cli"
        self.pretend_packaged(folder / "Clipz")
        (folder / name).touch()
        self.assertEqual(daemon.daemon_command(), [str(folder / name), "daemon", "--no-ui"])

    def test_packaged_hook_comes_before_one_on_path(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        for folder in (elsewhere, self.root / "app"):
            folder.mkdir(exist_ok=True)
            (folder / "clipz-hook").write_text("#!/bin/sh\n", encoding="utf-8")
            (folder / "clipz-hook").chmod(0o755)
        self.pretend_packaged(self.root / "app" / "Clipz", PATH=str(elsewhere))
        self.assertEqual(recorder.resolve_hook_script(), self.root / "app" / "clipz-hook")
        (self.root / "app" / "clipz-hook").unlink()
        if not sysinfo.IS_WINDOWS:
            self.assertEqual(recorder.resolve_hook_script(), elsewhere / "clipz-hook")

    @unittest.skipIf(sysinfo.IS_WINDOWS, "only gpu-screen-recorder has a hook")
    def test_source_folder_uses_its_own_hook(self) -> None:
        """An installed Clipz of another version would not know what the clip was asked for."""
        with mock.patch("clipz.recorder.shutil.which", return_value="/usr/bin/clipz-hook"):
            self.assertEqual(recorder.resolve_hook_script(), Path(recorder.__file__).resolve().parent.parent / "bin" / "clipz-hook")

    @unittest.skipUnless(sysinfo.IS_LINUX, "gpu-screen-recorder runs only on Linux")
    def test_shutdown_waits_for_a_clip_that_is_still_being_filed(self) -> None:
        folder = self.root / "mount"
        self.pretend_packaged(folder / "Clipz")
        hook = folder / "clipz-hook"
        hook.write_text("#!/bin/sh\nsleep 1.5\n", encoding="utf-8")
        hook.chmod(0o755)
        self.assertEqual(recorder._hook_pids(), [])
        running = subprocess.Popen([str(hook), "/tmp/clip.mp4", "replay"])
        self.addCleanup(running.wait)
        began = time.monotonic()
        recorder._wait_for_hooks(patience=20.0)
        self.assertIsNotNone(running.poll(), "the hook must be done before the AppImage takes its files away")
        self.assertLess(time.monotonic() - began, 10.0)

    def test_bundled_ffmpeg_comes_first(self) -> None:
        bundled = self.root / "app" / "bin"
        bundled.mkdir(parents=True)
        (bundled / ("ffmpeg.exe" if sysinfo.IS_WINDOWS else "ffmpeg")).touch(mode=0o755)
        self.pretend_packaged(self.root / "app" / "Clipz", PATH=os.pathsep.join(["/one", "/two"]))
        for _ in range(2):  # doing it twice must not add it twice
            sysinfo.setup_bundled_tools()
            path = os.environ["PATH"].split(os.pathsep)
            self.assertEqual(path[:3], [str(bundled), "/one", "/two"])
            self.assertEqual(path.count(str(bundled)), 1)


class GameNames(EngineTest):
    OLD = "Counter-Strike: Global Offensive"  # what CS2 still calls itself

    def test_events_and_status_use_the_current_name(self) -> None:
        clips: list[ClipRequest] = []
        engine = autoclip.AutoClipEngine(self.config(), on_trigger=clips.append)
        engine._hear(self.OLD, [Play("ace", time.time())])
        engine.stop()
        self.assertEqual([(clip.game, clip.trigger) for clip in clips], [("Counter-Strike 2", "Ace")])
        self.assertEqual(engine.status()["last_event"]["game"], "Counter-Strike 2")

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_saved_clips_use_the_current_name(self) -> None:
        cfg = self.config()
        for number, saved in enumerate((
            lambda file: recorder.write_pending_trigger("Ace", self.OLD) or recorder.handle_post_save_hook(file, "replay", cfg),
            lambda file: recorder.handle_post_save_hook(file, "replay", cfg, request=ClipRequest(game="csgo")),
        )):
            file = self.root / f"replay{number}.mp4"
            make_video(file, 1)
            result = saved(file)
            self.assertEqual(result["game"], "Counter-Strike 2")
            self.assertIn("Counter-Strike_2", Path(result["filepath"]).parent.name)
        self.assertEqual({clip["game"] for clip in ClipDatabase().list_clips()}, {"Counter-Strike 2"})

    def test_detected_window_uses_the_current_name(self) -> None:
        with (
            mock.patch.object(detector.GameWatcher, "running", return_value=None),
            mock.patch.multiple(sysinfo, IS_MACOS=False),
            mock.patch.object(detector, "_front_window", return_value=detector._Window("csgo_linux64", self.OLD)),
        ):
            context = detector.detect_active_context(self.config())
        self.assertEqual((context.game_name, context.source, context.is_game), ("Counter-Strike 2", "window", True))


class GameBeingPlayed(EngineTest):
    """clipz.detector.GameWatcher against made-up processes."""

    def setUp(self) -> None:
        super().setUp()
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.steam = self.root / "steamapps"
        self.steam.mkdir()
        for app_id, name in {"252950": "Rocket League", "1245620": "ELDEN RING", "431960": "Wallpaper Engine"}.items():
            text = f'"AppState" {{ "appid" "{app_id}" "name" "{name}" "installdir" "{name}" }}'
            (self.steam / f"appmanifest_{app_id}.acf").write_text(text, encoding="utf-8")

    def process(self, pid: int, exe: str, *argv: str, **environment: str) -> None:
        entry = self.proc / str(pid)
        entry.mkdir(exist_ok=True)
        (entry / "exe").unlink(missing_ok=True)
        (entry / "exe").symlink_to(exe)
        (entry / "comm").write_text(exe.rsplit("/", 1)[-1][:15] + "\n", encoding="utf-8")
        (entry / "cmdline").write_text("\0".join(argv or [exe]) + "\0", encoding="utf-8")
        (entry / "environ").write_text("".join(f"{name}={value}\0" for name, value in environment.items()), encoding="utf-8")

    def watcher(self) -> detector.GameWatcher:
        return detector.GameWatcher(self.config(), proc_root=self.proc, steam_dirs=[self.steam])

    def played(self) -> tuple[str, str, str]:
        game = self.watcher().running()
        return (game.name, game.program, game.steam_app_id) if game else ("", "", "")

    def linux(self) -> None:
        if sysinfo.IS_WINDOWS:
            self.skipTest("the made-up processes need symbolic links")
        self.enterContext(mock.patch.multiple(sysinfo, IS_LINUX=True, IS_MACOS=False))

    def test_one_game_for_as_long_as_it_runs(self) -> None:
        self.linux()
        watcher = self.watcher()
        self.process(30, "/games/RocketLeague", SteamAppId="252950")
        first = watcher.playing()
        self.assertEqual((first.name, first.pid, first.app_id), ("Rocket League", 30, "252950"))
        self.assertEqual(first.folder, self.steam / "common" / "Rocket League")
        self.process(31, "/games/reporter", SteamAppId="252950")
        self.assertIs(watcher.playing(), first)
        shutil.rmtree(self.proc / "30")
        self.assertEqual((watcher.playing().pid, watcher.playing().since), (31, first.since))
        shutil.rmtree(self.proc / "31")
        with mock.patch.object(detector, "_front_window", return_value=None):
            self.assertIsNone(watcher.playing())

    def test_steam_and_proton_on_linux(self) -> None:
        self.linux()
        self.process(10, "/usr/bin/bash")
        self.process(20, "/usr/bin/python3.14", "python3", "/steam/proton", "waitforexitandrun", SteamAppId="1245620")
        self.process(21, "/steam/reaper", SteamAppId="1245620")
        self.process(22, "/proton/wine64-preloader", "C:\\windows\\system32\\services.exe", SteamAppId="1245620")
        self.process(23, "/steam/wallpaper64", SteamAppId="431960")
        self.process(24, "/steam/shortcut", SteamAppId="0", STEAM_COMPAT_APP_ID="0")
        self.assertEqual(self.played(), ("", "", ""), "what Steam starts around a game is not the game")
        self.process(30, "/proton/wine64-preloader", "Z:\\games\\ELDEN RING\\Game\\eldenring.exe", SteamAppId="1245620")
        game = self.watcher().running()
        self.assertEqual((game.name, game.pid, game.steam_app_id, game.certain), ("ELDEN RING", 30, "1245620", True))
        self.assertEqual(game.path, "/games/ELDEN RING/Game/eldenring.exe")

    def test_games_without_steam_on_linux(self) -> None:
        self.linux()
        epic = "C:\\Program Files\\Epic Games\\rocketleague\\Binaries\\Win64\\RocketLeague.exe"
        self.process(40, "/usr/bin/wine-preloader", epic, "-nomovies", WINEPREFIX="/home/x/Prefixes/rl")
        game = self.watcher().running()
        self.assertEqual((game.name, game.program, game.steam_app_id), ("Rocket League", "RocketLeague.exe", ""))
        self.assertEqual(game.path, "/home/x/Prefixes/rl/dosdevices/c:/Program Files/Epic Games/rocketleague/Binaries/Win64/RocketLeague.exe")
        self.process(40, "/usr/bin/wine-preloader", "Z:\\home\\x\\Games\\Heroic\\Hades II\\Ship\\Hades2.exe")
        self.assertEqual(self.played()[0], "Hades II")
        with mock.patch.object(sysinfo, "process_argv", return_value=["java", "-cp", "/home/x/.minecraft/libraries/a.jar", "Main"]):
            self.process(40, "/usr/lib/jvm/bin/java")
            self.assertEqual(self.played()[0], "Minecraft")
        with mock.patch.object(sysinfo, "process_argv", return_value=["java", "-jar", "idea.jar"]):
            self.assertEqual(self.played()[0], "", "not every Java program is Minecraft")

    def test_a_settled_process_is_not_looked_at_again(self) -> None:
        self.linux()
        for pid in range(100, 160):
            self.process(pid, "/usr/bin/bash")
        watcher = self.watcher()
        for _ in range(watcher._LOOKS):
            self.assertIsNone(watcher.running())
        with mock.patch.object(watcher, "_look_at", wraps=watcher._look_at) as look:
            self.assertIsNone(watcher.running())
            self.assertEqual(look.call_count, 0)
            self.process(161, "/usr/bin/bash", SteamAppId="252950")
            self.assertIsNone(watcher.running())
            self.process(161, "/steam/RocketLeague", SteamAppId="252950")  # the script has become the game
            self.assertEqual(watcher.running().name, "Rocket League")
            self.assertLessEqual(look.call_count, 2)
        shutil.rmtree(self.proc / "161")
        self.assertIsNone(watcher.running())

    def test_launcher_folders_and_focus_on_windows(self) -> None:
        programs = {
            4: r"C:\Windows\explorer.exe",
            8: r"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
            12: r"C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\games\Tom Clancy's Rainbow Six Siege\RainbowSix.exe",
        }
        focus: list = [(4, "Desktop")]
        self.enterContext(mock.patch.multiple(
            sysinfo, IS_LINUX=False, IS_MACOS=False, list_pids=lambda: list(programs),
            process_image_path=lambda pid: programs.get(pid, ""), foreground_window=lambda: focus[0],
        ))  # fmt: skip
        self.assertEqual(self.played()[:2], ("Rainbow Six Siege", "RainbowSix.exe"))
        programs[12] = r"C:\XboxGames\Avowed\Content\Avowed\Binaries\WinGDK\Avowed-WinGDK-Shipping.exe"
        self.assertEqual(self.played()[0], "Avowed")
        programs[16] = r"D:\Riot Games\VALORANT\live\ShooterGame\Binaries\Win64\VALORANT-Win64-Shipping.exe"
        programs[20] = r"D:\Riot Games\Riot Client\RiotClientServices.exe"
        self.assertEqual(self.played()[0], "VALORANT", "the newest of two")
        focus[0] = (12, "Avowed")
        self.assertEqual(self.played()[0], "Avowed", "the one in front of two")

    def test_unknown_windows_are_only_a_guess(self) -> None:
        self.linux()
        watcher = self.watcher()
        mystery = detector._Window("mystery", "Mystery Game", fullscreen=True)
        with mock.patch.object(detector, "_front_window", return_value=mystery) as look:
            game = watcher.current()
            self.assertEqual((game.name, game.certain), ("Mystery Game", False))
            self.assertEqual(watcher.current(), game)
            self.assertEqual(look.call_count, 1, "that question starts another program, so it is not asked every time")
        for program, title, fullscreen in (("firefox", "News", True), ("krita", "Drawing.kra", False)):
            with mock.patch.object(detector, "_front_window", return_value=detector._Window(program, title, fullscreen)):
                self.assertIsNone(self.watcher().current(), program)

    def test_only_games_name_clips(self) -> None:
        self.enterContext(mock.patch.multiple(sysinfo, IS_MACOS=False, list_pids=lambda: []))
        for program, title, fullscreen, name in (
            ("cmd", r"C:\Windows\system32\cmd.exe", True, "Desktop"),
            ("python", r"C:\Python\python.exe", False, "Desktop"),
            ("emulator", r"C:\Games\emulator.exe", True, "emulator"),
            ("dwarfort", "Dwarf Fortress", True, "Dwarf Fortress"),
            ("RocketLeague", "Rocket League (64-bit, DX11)", False, "Rocket League"),
            ("steam_app_480", "Something", True, "Something"),
            ("krita", "Drawing.kra", False, "Desktop"),
        ):
            with (
                mock.patch.object(detector, "_front_window", return_value=detector._Window(program, title, fullscreen)),
                mock.patch.object(detector.GameWatcher, "running", return_value=None),
            ):
                context = detector.detect_active_context(self.config())
            self.assertEqual((context.game_name, context.is_game), (name, name != "Desktop"), title)


def make_video(file: Path, seconds: float) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=30:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-pix_fmt", "yuv420p", str(file)],
        check=True, timeout=60,
    )  # fmt: skip


def video_times(file: Path) -> list[float]:
    """When each picture of a video is shown."""
    listing = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(file)],
        capture_output=True, text=True, check=True, timeout=60,
    )  # fmt: skip
    return sorted(float(line.strip(",")) for line in listing.stdout.split())


def wait_until(check, seconds: float):
    deadline = time.time() + seconds
    while time.time() < deadline:
        found = check()
        if found:
            return found
        time.sleep(0.2)
    return check()


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class LongRecordings(EngineTest):
    def test_recording_survives_the_death_of_ffmpeg(self) -> None:
        buffer = ffbuffer.FFmpegReplayBuffer(self.config())
        buffer.start()
        self.addCleanup(buffer.stop)
        self.assertIsNone(buffer.toggle_recording())
        time.sleep(3.0)
        self.assertIsNone(buffer.ended_recording(), "it is still going")
        buffer.proc._ffmpeg.kill()
        buffer.proc._ffmpeg.wait()
        ended = buffer.ended_recording()
        self.assertIsNotNone(ended)
        self.assertIsNone(buffer.ended_recording(), "reported once")
        self.assertGreater(probe_media(ended).duration_sec, 1.0)

        self.assertEqual(buffer.leftover_recordings(), [ended], "a crash of Clipz leaves the same file behind")
        finished = ffbuffer.finish_recording(ended)
        self.assertEqual(finished, ended.with_suffix(".mp4"))
        self.assertFalse(ended.exists())
        self.assertGreater(probe_media(finished).duration_sec, 1.0)
        self.assertEqual([p.name for p in finished.parent.glob(".*")], [])

    def test_one_capture_feeds_the_buffer_and_the_recording(self) -> None:
        buffer = ffbuffer.FFmpegReplayBuffer(self.config())
        buffer.start()
        self.addCleanup(buffer.stop)
        with mock.patch.object(ffbuffer, "_Capture", side_effect=AssertionError("a second capture was started")):
            self.assertIsNone(buffer.toggle_recording())
            time.sleep(9)  # longer than the ring, so most of the recording is no longer in it
            clip = buffer.save(4)
            recording = buffer.toggle_recording()
        self.assertTrue(buffer.is_running())
        self.assertLess(probe_media(clip).duration_sec, 7)
        times = video_times(ffbuffer.finish_recording(recording))
        self.assertGreater(times[-1] - times[0], 8.0)
        steps = [later - earlier for earlier, later in zip(times, times[1:])]
        self.assertAlmostEqual(min(steps), 1 / 30, delta=0.004, msg="no picture twice")
        self.assertAlmostEqual(max(steps), 1 / 30, delta=0.004, msg="no picture missing")

    def test_the_ring_keeps_what_is_asked_and_finds_an_old_stretch(self) -> None:
        with mock.patch.object(ffbuffer, "longest_buffer", return_value=20):
            buffer = ffbuffer.FFmpegReplayBuffer(self.config())
            buffer.hold(14)
            buffer.start()
            self.addCleanup(buffer.stop)
            time.sleep(16)
            now = time.time()
            clip, ended = buffer.save_stretch(now - 11, now - 7)
            self.assertLess(abs(ended - (now - 7)), 2.6)
            self.assertGreaterEqual(ended, now - 7)
            self.assertLess(probe_media(clip).duration_sec, 9)
            self.assertLess(probe_media(buffer.save()).duration_sec, 9, "a clip stays as long as the user chose")
            self.assertGreater(len(buffer._segments()), 6)
            buffer.hold(0)
            time.sleep(1.5)
            self.assertLessEqual(len(buffer._segments()), 7)

    def test_recording_is_kept_when_it_cannot_become_an_mp4(self) -> None:
        broken = self.root / "Recording_x.ts"
        broken.write_bytes(b"this is no video")
        with mock.patch("sys.stderr"):
            self.assertEqual(ffbuffer.finish_recording(broken), broken)
        self.assertEqual(broken.read_bytes(), b"this is no video")
        self.assertEqual(list(self.root.glob("*.mp4")) + list(self.root.glob(".*")), [])

    def test_stopping_clipz_files_the_recording_and_what_a_crash_left(self) -> None:
        cfg = self.config()
        save_config(cfg)
        staging = self.root / "staging"
        staging.mkdir()
        leftover = staging / "Recording_2026-01-02_03-04-05.ts"
        make_video(leftover, 2)
        (staging / ".Recording_2026-01-02_03-04-05.1.part.mp4").write_bytes(b"half")
        process = daemon.spawn_daemon()
        try:
            def recording() -> bool:
                return ((daemon.read_status() or {}).get("recorder") or {}).get("state") == "recording"

            self.assertTrue(wait_until(recording, 40))
            rescued = wait_until(lambda: list((self.root / "clips").rglob("*Recording*.mp4")), 30)
            self.assertEqual(len(rescued), 1)
            self.assertEqual(rescued[0].parent.name, "Desktop")
            self.assertEqual([p.name for p in staging.iterdir() if p.is_file()], [])

            self.assertTrue(recorder.toggle_regular_recording())
            time.sleep(3)
            self.assertTrue(daemon.stop_daemon(timeout=30))
            files = list((self.root / "clips").rglob("*Recording*.mp4"))
            self.assertEqual(len(files), 2, "stopping Clipz must not throw a running recording away")
            self.assertTrue(all(probe_media(file).duration_sec > 1 for file in files))
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)


def cs2(
    *, kills=0, headshots=0, health=100, money=0, phase="live", who="1", weapon="", stats=None, bomb="", match="live",
    mode="competitive", score=(0, 0),
) -> dict:  # fmt: skip
    """A report of Counter-Strike 2 from a player on the CT side."""
    return {
        "provider": {"name": "Counter-Strike: Global Offensive", "appid": 730, "steamid": "1"},
        "map": {"mode": mode, "phase": match, "team_ct": {"score": score[0]}, "team_t": {"score": score[1]}},
        "round": {"phase": phase, "bomb": bomb},
        "player": {
            "steamid": who,
            "team": "CT",
            "state": {"health": health, "money": money, "round_kills": kills, "round_killhs": headshots},
            "match_stats": stats or {},
            "weapons": {
                "weapon_0": {"name": "weapon_knife", "type": "Knife", "state": "active" if weapon == "knife" else "holstered"},
                "weapon_1": {"name": "weapon_taser", "state": "active" if weapon == "zeus" else "holstered"},
            },
        },
    }


def dota(*, winner="none", aegis=False, **player) -> dict:
    return {
        "provider": {"name": "Dota 2", "appid": 570},
        "map": {"matchid": "7", "win_team": winner},
        "player": {"team_name": "radiant", "kills": 0, "deaths": 0, "assists": 0, "kill_streak": 0, **player},
        "items": {"slot0": {"name": "item_aegis" if aegis else "item_tango"}},
    }


class WhenItWasPlayed(unittest.TestCase):
    def test_a_night_does_not_end_at_midnight(self) -> None:
        def title(played: tuple[int, int], now: tuple[int, int]) -> str:
            moment = dt.datetime(2026, 3, played[0], played[1], 30)
            clip = {"id": 1, "game": "Counter-Strike 2", "trigger_type": "Kill", "duration_sec": 10, "created_at": moment.timestamp()}
            return catalog.sessions([clip])[0].title(dt.datetime(2026, 3, now[0], now[1], 45)).removesuffix(" in Counter-Strike 2")

        self.assertEqual(title((10, 0), now=(10, 0)), "Tonight")
        self.assertEqual(title((9, 22), now=(10, 1)), "Tonight")
        self.assertEqual(title((9, 14), now=(10, 1)), "Yesterday afternoon")
        self.assertEqual(title((10, 1), now=(10, 14)), "Last night")
        self.assertEqual(title((9, 22), now=(10, 14)), "Last night")
        self.assertEqual(title((10, 9), now=(10, 14)), "Earlier today")


class WhatTheGamesReport(unittest.TestCase):
    def heard(self, analyzer, *reports: dict) -> list[list[str]]:
        self.plays = [analyzer.inspect(report, now=100.0 + number) for number, report in enumerate(reports)]
        return [[play.label or play.key for play in plays] for plays in self.plays]

    def test_kills_of_a_round(self) -> None:
        reports = cs2(), cs2(kills=1), cs2(kills=2, headshots=1), cs2(kills=3, headshots=1), cs2(kills=5, headshots=1), cs2(phase="freezetime")
        heard = self.heard(autoclip.CS2GSIAnalyzer(), *reports)
        self.assertEqual(heard, [[], ["kill"], ["kill", "headshot", "double"], ["kill", "triple"], ["kill", "kill", "ace"], []])

    def test_nobody_elses_plays(self) -> None:
        reports = cs2(kills=1), cs2(kills=4, who="2"), cs2(kills=1, health=0), cs2(phase="freezetime"), cs2(kills=3, match="warmup")
        self.assertEqual(self.heard(autoclip.CS2GSIAnalyzer(), *reports), [[]] * 5)
        self.assertEqual(autoclip.CS2GSIAnalyzer().inspect({"provider": [], "player": "x", "round": 3}), [])

    def test_weapons_defuse_and_win(self) -> None:
        for held, paid, heard in (("knife", 1500, ["kill", "knife"]), ("knife", 300, ["kill"]), ("zeus", 100, ["kill", "zeus"])):
            reports = cs2(weapon=held, money=1000), cs2(weapon=held, money=1000 + paid, kills=1)
            self.assertEqual(self.heard(autoclip.CS2GSIAnalyzer(), *reports)[1], heard)
        over = {"phase": "over", "bomb": "defused"}
        self.assertEqual(self.heard(autoclip.CS2GSIAnalyzer(), cs2(), cs2(**over), cs2(**over, stats={"mvps": 1}))[2], ["mvp", "defuse"])
        self.assertEqual([play.at for play in self.plays[2]], [101.0, 101.0], "when the round ended")
        for score, heard in (((13, 3), ["win"]), ((3, 13), [])):
            self.assertEqual(self.heard(autoclip.CS2GSIAnalyzer(), cs2(), cs2(phase="over", match="gameover", score=score))[1], heard)

    def test_dota(self) -> None:
        reports = (
            dota(), dota(kills=1, kill_streak=1), dota(kills=2, kill_streak=2), dota(kills=3, kill_streak=3), dota(kills=3, kill_streak=3, aegis=True),
            dota(kills=3, deaths=1, assists=2, aegis=True), dota(kills=3, deaths=1, assists=2, aegis=True, winner="radiant"),
        )  # fmt: skip
        heard = [[], ["kill"], ["kill", "double"], ["kill", "triple", "KillingSpree"], ["aegis"], ["assist", "death"], ["win"]]
        self.assertEqual(self.heard(autoclip.Dota2GSIAnalyzer(), *reports), heard)
        self.assertEqual(autoclip.Dota2GSIAnalyzer().inspect({"player": {"team2": {"player0": {"kills": 9}}}}), [])


class SettingsOfOlderVersions(EngineTest):
    def test_the_plays_that_a_player_had_chosen(self) -> None:
        kills = ["double", "triple", "quad", "ace"]
        for fewest, defuses in ((2, True), (3, False), (4, True), (5, False)):
            file = self.root / "old.toml"
            chosen = f"gsi_min_multikill = {fewest}\ngsi_clip_bomb_defuse = {str(defuses).lower()}\n"
            file.write_text(f"[autoclip]\n{chosen}", encoding="utf-8")
            settings = settings_for(load_config(file), "Counter-Strike 2")
            self.assertEqual([key for key in kills if settings.catches(key)], kills[fewest - 2 :])
            self.assertEqual((settings.catches("kill"), settings.catches("defuse")), (False, defuses))


class FromPlaysToClips(EngineTest):
    """clipz.moments.Collector. The times are seconds, and nothing really waits."""

    def collector(self, game: str, **chosen) -> moments.Collector:
        cfg = self.config()
        cfg["recorder"]["replay_seconds"] = 60
        cfg["autoclip"].update(seconds_before=12, post_event_delay_seconds=4, games={game: chosen} if chosen else {})
        return moments.Collector(cfg, game)

    def clips(self, collector: moments.Collector, *plays: tuple[str, float]) -> list[tuple[str, float, float]]:
        """What comes of `plays` when each is reported as it happens."""
        found, now = [], 0.0
        for key, at in plays:
            while now < at:
                found += collector.due(now)
                now += 0.25
            collector.add(Play(key, at), at)
        while now < plays[-1][1] + 120:
            found += collector.due(now)
            now += 0.25
        return [(clip.trigger, clip.start, clip.end) for clip in found]

    def test_plays_that_belong_together(self) -> None:
        two = ("kill", 100), ("kill", 109), ("double", 109)
        self.assertEqual(self.clips(self.collector("War Thunder"), *two), [("DoubleKill", 88, 113)])
        only_doubles = self.collector("Counter-Strike 2", plays={"double": True})
        self.assertEqual(self.clips(only_doubles, *two), [("DoubleKill", 88, 113)], "from the first kill, and no clip of it alone")
        apart = ("goal", 100), ("goal", 140)
        self.assertEqual(self.clips(self.collector("Rocket League"), *apart), [("Goal", 88, 104), ("Goal", 128, 144)])

    def test_the_best_play_names_the_clip(self) -> None:
        collector = self.collector("Rocket League")
        for play in (Play("goal", 100), Play("special_goal", 100, "OvertimeGoal"), Play("win", 101, final=True)):
            collector.add(play, 101)
        self.assertEqual(collector.due(105.9), [])
        self.assertEqual([(clip.trigger, clip.end) for clip in collector.due(106.1)], [("Victory", 105)], "a match that is over does not wait")
        collector.add(Play("goal", 200), 200)
        collector.add(Play("special_goal", 200, "OvertimeGoal"), 200)
        self.assertEqual([clip.trigger for clip in collector.finish(201)], ["OvertimeGoal"])

    def test_what_the_player_chose_for_the_game(self) -> None:
        goal = ("goal", 100)
        self.assertEqual(self.clips(self.collector("Rocket League", before=30, after=10), goal), [("Goal", 70, 110)])
        self.assertEqual(self.clips(self.collector("Rocket League", enabled=False), goal), [])
        self.assertEqual(self.clips(self.collector("Rocket League", plays={"goal": False}), goal, ("cue", 150)), [("Cue", 138, 154)])

    def test_a_clip_never_outgrows_the_buffer(self) -> None:
        kills = [("kill", 100 + 10 * number) for number in range(12)]
        clips = self.clips(self.collector("War Thunder"), *kills)
        self.assertGreater(len(clips), 1)
        self.assertTrue(all(end - start <= 60 for _name, start, end in clips))
        self.assertTrue(all(any(start <= at <= end for _name, start, end in clips) for _key, at in kills))

    def test_a_round_that_is_reported_afterwards(self) -> None:
        with mock.patch.object(GameProfile, "here", return_value=True):
            self.assertEqual(moments.buffer_seconds(self.config(), "Rainbow Six Siege"), 330)
            collector = self.collector("Rainbow Six Siege")
        for play in (Play("kill", 800), Play("kill", 806), Play("double", 806, final=True)):
            collector.add(play, 1000)
        self.assertEqual([(clip.trigger, clip.start, clip.end) for clip in collector.due(1001.1)], [("DoubleKill", 788, 810)])

    def test_marks(self) -> None:
        for at, label, rank in ((10.0, "Kill", 10), (10.0, "DoubleKill", 20), (15.0, "Kill", 10), (99.0, "Kill", 10)):
            moments.remember(at, "War Thunder", label, rank)
        moments.remember(12.0, "Rocket League", "Goal", 20)
        self.assertEqual(moments.marks_between(8.0, 20.0, "War Thunder"), [(2.0, "DoubleKill"), (7.0, "Kill")])


class FakeListener(Source):
    def listen(self) -> None:
        self.heard_at = time.time()
        self.stopping.wait(30)


class Listening(EngineTest):
    """clipz.autoclip.AutoClipEngine, with shorter waits."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.multiple(moments, _JOIN=0.3, _MULTI_KILL=0.3, _SETTLE=0.05))
        self.saved: list[ClipRequest] = []

    def engine(self, **chosen) -> autoclip.AutoClipEngine:
        cfg = self.config()
        cfg["autoclip"].update(seconds_before=2, post_event_delay_seconds=0, cooldown_seconds=0, gsi_enabled=False, log_watchers=[])
        cfg["autoclip"].update(chosen)
        engine = autoclip.AutoClipEngine(cfg, on_trigger=self.saved.append)
        engine.start()
        self.addCleanup(engine.stop)
        return engine

    def names(self) -> list[tuple[str, str]]:
        return [(clip.game, clip.trigger) for clip in self.saved]

    def test_pictures_that_the_player_picked(self) -> None:
        cue, cfg = {"name": "Boss", "image": "boss.png", "area": [0.1, 0.1, 0.2, 0.1]}, self.config()
        cfg["autoclip"]["games"] = {"Celeste": {"cues": [cue, {**cue, "name": "Death", "on": False}]}}
        engine = autoclip.AutoClipEngine(cfg, on_trigger=lambda _clip: None)
        with mock.patch.object(screen.Listener, "start") as start:  # no test looks at the real screen
            engine.follow(RunningGame("Celeste", 3, "504230"))
            start.assert_called_once_with()
            self.assertEqual((engine.status()["source"]["game"], engine.status()["cues"]), ("Celeste", 1))
            self.assertFalse(engine._listens_to("Celeste"), "rules for its log still count")
            engine.follow(None)
        self.assertEqual((engine.status()["source"], engine.status()["cues"]), (None, 0))

    def test_the_listener_runs_while_its_game_does(self) -> None:
        opened: list[FakeListener] = []

        def open_sources(settings, game, report):
            opened.append(FakeListener(profile_of(game.name), settings, game, report))
            return opened[-1:]

        with mock.patch.object(autoclip, "open_sources", open_sources):
            engine, game = self.engine(), RunningGame("Rocket League", 10, "252950")
            self.assertIsNone(engine.status()["source"])
            engine.follow(game)
            engine.follow(game)
            self.assertEqual(len(opened), 1)
            self.assertTrue(wait_until(lambda: engine.status()["source"]["heard_at"], 5))
            self.assertEqual((engine.status()["source"]["game"], engine.status()["cues"]), ("Rocket League", 0))
            opened[0].play("goal")
            engine.follow(None)
        self.assertEqual(self.names(), [("Rocket League", "Goal")], "saved when the game ends")
        self.assertTrue(opened[0].stopping.is_set())
        self.assertIsNone(engine.status()["source"])

    def test_no_listener_when_the_game_is_switched_off(self) -> None:
        engine = self.engine(games={"Team Fortress 2": {"enabled": False}})
        engine.follow(RunningGame("Team Fortress 2", 10))
        self.assertIsNone(engine.status()["source"])
        engine._hear_a_loud_moment()
        engine.follow(RunningGame("Some Game", 11))
        engine._hear_a_loud_moment()
        engine.follow(None)
        self.assertEqual(self.names(), [("Some Game", "AudioSpike")])
        with mock.patch.object(autoclip, "open_sources", side_effect=OSError("no")), mock.patch("sys.stderr"):
            engine.follow(RunningGame("Team Fortress 2", 12))

    def test_game_state_reports_become_a_clip(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        engine = self.engine(gsi_enabled=True, gsi_port=port)
        engine.follow(RunningGame("Counter-Strike 2", 10, "730"))
        before = time.time()
        for report in (cs2(), cs2(kills=1), cs2(kills=2), cs2(kills=3), cs2(kills=3, phase="over")):
            send_report(port, report)
        self.assertTrue(wait_until(lambda: self.saved, 5))
        self.assertEqual(self.names(), [("Counter-Strike 2", "TripleKill")])
        self.assertAlmostEqual(self.saved[0].start, before - 2, delta=1.0)
        self.assertEqual(engine.status()["source"]["problem"], "")
        self.assertGreater(engine.status()["source"]["heard_at"], before)
        with mock.patch.object(engine, "_SILENCE", -1):
            self.assertIn("Restart Counter-Strike 2", engine.status()["source"]["problem"])


def send_report(port: int, report: dict) -> None:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/gsi", json.dumps(report).encode(), method="POST")
    with urllib.request.urlopen(request, timeout=5) as answer:
        assert answer.status == 200


class NotesForTheHook(EngineTest):
    """How a clip of gpu-screen-recorder gets its name, its length and its marks."""

    @unittest.skipUnless(HAS_FFMPEG and sysinfo.IS_LINUX, "needs ffmpeg and the signals of Linux")
    def test_every_file_gets_its_own_note(self) -> None:
        cfg, now, signals = self.config(), time.time(), []
        moments.remember(now - 5, "Rocket League", "Goal", 20)
        with (
            mock.patch.object(recorder, "read_recorder_pid", return_value=4242),
            mock.patch.object(recorder.os, "kill", lambda pid, number: signals.append((pid, number))),
        ):
            self.assertTrue(recorder.save_clip(ClipRequest("Goal", "Rocket League", now - 9, now - 2)))
        self.assertEqual(signals, [(4242, recorder._signal_for_seconds(9))])

        def saved(name: str, clip_type: str) -> dict:
            file = self.root / name
            make_video(file, 12)
            return recorder.handle_post_save_hook(file, clip_type, cfg)

        self.assertEqual(saved("Video_x.mp4", "regular")["trigger"], "Recording", "a recording never takes a note")
        clip = saved(time.strftime("Replay_%Y-%m-%d_%H-%M-%S.mp4"), "replay")
        self.assertEqual((clip["game"], clip["trigger"]), ("Rocket League", "Goal"))
        self.assertAlmostEqual(clip["duration_sec"], 7, delta=2.2)
        stored = next(each for each in ClipDatabase().list_clips() if each["trigger_type"] == "Goal")["marks"]
        [(at, label)] = json.loads(stored) if isinstance(stored, str) else stored
        self.assertEqual(label, "Goal")
        self.assertAlmostEqual(clip["duration_sec"] - at, 3, delta=0.3, msg="three seconds before the end")
        self.assertEqual(saved("Replay_y.mp4", "replay")["trigger"], "Manual", "every note counts once")

    def test_the_recorder_command(self) -> None:
        cfg = self.config()
        cfg["recorder"]["replay_seconds"] = 60
        backend = recorder.ReplayDaemon(cfg)
        self.assertEqual(backend.restart_reason(), "")
        backend.hold(330)
        self.assertTrue(backend.restart_reason())
        command = recorder.build_gsr_command(cfg, backend.staging_dir, hold=330)
        self.assertEqual(command[command.index("-r") + 1], "330")
        self.assertEqual(command[command.index("-ro") + 1], str(backend.staging_dir))
        (backend.staging_dir / "Video_x.mp4").write_bytes(b"x")
        self.assertEqual(backend.restart_reason(), "", "never in the middle of a recording")


class FakeRegistry:
    HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER, KEY_READ, KEY_WOW64_32KEY, KEY_WOW64_64KEY = "machine", "user", 0, 1, 2

    def __init__(self, programs: dict[str, dict[str, str]]) -> None:
        self.programs = programs

    def OpenKey(self, parent, name, *_options):  # noqa: N802
        if parent == "user":
            raise OSError("nothing here")
        return nullcontext(self.programs if parent == "machine" else parent[name])

    def QueryInfoKey(self, key):  # noqa: N802
        return (len(key), 0, 0)

    def EnumKey(self, key, number):  # noqa: N802
        return list(key)[number]

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in key:
            raise OSError(name)
        return (key[name], 1)


class GamesOnThisComputer(EngineTest):
    def steam(self, **games: str) -> Path:
        library = self.root / "steamapps"
        library.mkdir()
        for app_id, name in games.items():
            text = f'"AppState" {{ "appid" "{app_id[1:]}" "name" "{name}" "installdir" "{name}" }}'
            (library / f"appmanifest_{app_id[1:]}.acf").write_text(text, encoding="utf-8")
        return library

    def test_steam_and_epic(self) -> None:
        library = self.steam(
            _730="Counter-Strike 2", _252950="Rocket League", _3059520="F1® 25", _228980="Steamworks Common Redistributables",
            _2805730="Proton 9.0 (Beta)", _1628350="Steam Linux Runtime 3.0 (sniper)", _250820="SteamVR", _258550="Rust Dedicated Server",
        )  # fmt: skip
        epic = self.root / ".config/heroic/legendaryConfig/legendary"
        epic.mkdir(parents=True)
        bought = {"Sugar": {"title": "Rocket League®", "install_path": "/epic/rl"}, "a": {"title": "Celeste", "install_path": "/epic/celeste"}}
        (epic / "installed.json").write_text(json.dumps({**bought, "b": {"title": "Add-on", "is_dlc": True}}), encoding="utf-8")
        with (
            mock.patch.object(detector, "_steam_library_dirs", return_value=[library]),
            mock.patch.object(Path, "home", return_value=self.root),
            mock.patch.multiple(sysinfo, IS_LINUX=True, IS_WINDOWS=False, IS_MACOS=False),
        ):
            games = detector.games_on_this_computer(self.config())
        self.assertEqual([(game.name, game.app_id) for game in games], [
            ("Celeste", ""), ("Counter-Strike 2", "730"), ("F1 25", "3059520"), ("Rocket League", "252950"),
        ])  # fmt: skip
        self.assertEqual(games[-1].folder, library / "common" / "Rocket League")

    def test_other_stores_on_windows(self) -> None:
        manifests = self.root / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests"
        manifests.mkdir(parents=True)
        for number, item in enumerate((
            {"DisplayName": "Rocket League®", "InstallLocation": "C:\\Epic\\rocketleague", "AppName": "Sugar", "MainGameAppName": "Sugar"},
            {"DisplayName": "Unreal Engine", "AppName": "UE_5.3", "AppCategories": ["public", "engines"]},
            {"DisplayName": "Hats", "AppName": "Hats", "MainGameAppName": "Sugar"},
        )):
            (manifests / f"{number}.item").write_text(json.dumps(item), encoding="utf-8")
        registry = FakeRegistry({
            "Uplay Install 635": {"DisplayName": "Tom Clancy's Rainbow Six® Siege", "InstallLocation": "D:/Siege"},
            "Riot Game valorant.live": {"DisplayName": "VALORANT", "InstallLocation": "C:/Riot Games/VALORANT/live"},
            "Overwatch": {"DisplayName": "Overwatch", "UninstallString": "Uninstaller.exe --uid=prometheus"},
            "Battle.net": {"DisplayName": "Battle.net", "UninstallString": "Uninstaller.exe --uid=battle.net"},
            "7-Zip": {"DisplayName": "7-Zip", "UninstallString": "Uninstall.exe"},
        })
        with (
            mock.patch.object(detector, "_steam_library_dirs", return_value=[]),
            mock.patch.object(detector, "_xbox_games", return_value=[]),
            mock.patch.object(Path, "home", return_value=self.root),
            mock.patch.multiple(sysinfo, IS_LINUX=False, IS_WINDOWS=True, IS_MACOS=False),
            mock.patch.dict(os.environ, ProgramData=str(self.root), APPDATA=str(self.root)),
            mock.patch.dict(sys.modules, winreg=registry),
        ):
            games = detector.games_on_this_computer(self.config())
        self.assertEqual([game.name for game in games], ["Overwatch 2", "Rainbow Six Siege", "Rocket League", "VALORANT"])

    def test_every_profile_is_known_by_its_program_too(self) -> None:
        from clipz.games import _PROGRAMS
        from clipz.games_live import PROFILES

        java = {"Minecraft"}
        self.assertEqual({profile.name for profile in PROFILES} - set(_PROGRAMS.values()) - java, set())

    @unittest.skipIf(sysinfo.IS_MACOS, "Rocket League is not made for Macs")
    def test_rocket_league_is_set_up(self) -> None:
        folder = self.root / "common" / "rocketleague"
        settings = folder / "TAGame" / "Config" / "DefaultStatsAPI.ini"
        settings.parent.mkdir(parents=True)
        settings.write_text("[TAGame.MatchStatsExporter_TA]\nPacketSendRate=0\n", encoding="utf-8")
        app = detector.SteamApp("252950", "Rocket League", "rocketleague", self.root, folder)
        cfg = self.config()
        with mock.patch.object(integrations, "steam_apps", return_value=[app]):
            status = next(each for each in integrations.detect(cfg) if each.name == "Rocket League")
            self.assertEqual((status.found, status.state, status.cfg_file), (True, "missing", settings))
            self.assertEqual([path for _status, path in integrations.ensure_all(cfg)], [settings])
            self.assertEqual({each.name: each.state for each in integrations.detect(cfg)}["Rocket League"], "installed")
            self.assertEqual(integrations.ensure_all(cfg), [])

    def test_no_test_can_set_up_a_real_game(self) -> None:
        elsewhere = tempfile.TemporaryDirectory(prefix="clipz_real_game_")
        self.addCleanup(elsewhere.cleanup)
        folder = Path(elsewhere.name)
        (folder / "game" / "csgo").mkdir(parents=True)
        app = detector.SteamApp("730", "Counter-Strike 2", "Counter-Strike Global Offensive", folder, folder)
        with mock.patch.object(integrations, "steam_apps", return_value=[app]), self.assertRaisesRegex(AssertionError, "real game"):
            integrations.ensure_all(self.config())
        self.assertEqual([path for path in folder.rglob("*") if path.is_file()], [])


class SlowRecorder(recorder.ReplayDaemon):
    """One that takes its time to start, and then does not."""

    def __init__(self, cfg: dict) -> None:
        super().__init__(cfg)
        self.asked, self.go_on = threading.Event(), threading.Event()

    def start(self) -> int:
        self.proc = mock.Mock(pid=4242, **{"poll.return_value": None})  # it runs, but not for long
        self.asked.set()
        self.go_on.wait(30)
        self.proc = None
        raise RuntimeError("There is no screen here")


class StatusOfTheDaemon(EngineTest):
    @contextmanager
    def running(self) -> Iterator[SlowRecorder]:
        """The daemon in a thread of this test, from when it starts its recorder until it has ended."""
        slow = SlowRecorder(self.config())
        with (
            mock.patch.object(cli, "create_replay_backend", return_value=slow),
            mock.patch.object(cli, "running_game", return_value=RunningGame("Celeste", 3, "504230", since=5.0)),
            mock.patch.object(daemon, "_is_daemon_process", return_value=True),
            mock.patch("sys.stderr"),
        ):
            thread = threading.Thread(target=cli._cmd_daemon, args=(self.config(), False))
            thread.start()
            try:
                self.assertTrue(slow.asked.wait(10))
                yield slow
            finally:
                slow.go_on.set()
                daemon.stop_path().write_text("stop", encoding="utf-8")
                thread.join(20)
            self.assertFalse(thread.is_alive())
            self.assertIsNone(daemon.read_status(), "nothing is left of it")

    def test_it_is_there_at_once_and_stays_fresh_while_the_recorder_starts(self) -> None:
        with self.running() as slow:
            first = daemon.read_status()
            self.assertIn("gsi", first["autoclip"], "complete before the recorder has started")
            self.assertTrue(wait_until(lambda: daemon.read_status()["game"], 5))
            time.sleep(2.5)
            later = daemon.read_status()
            self.assertEqual((later["recorder"]["state"], later["recorder"]["running"]), ("starting", False), "not recording yet")
            self.assertEqual(later["game"], {"name": "Celeste", "app_id": "504230", "since": 5.0})
            self.assertGreater(later["updated"], first["updated"] + 1.0, "or the app would call it stale")
            slow.go_on.set()
            self.assertTrue(wait_until(lambda: daemon.read_status()["recorder"]["error"], 5))
            self.assertEqual(daemon.read_status()["recorder"]["error"], "There is no screen here")

    def test_a_daemon_that_hangs_does_not_look_alive(self) -> None:
        with mock.patch.object(cli, "_HANGS_AFTER", 0.5), self.running():
            time.sleep(1.5)
            last = daemon.read_status()["updated"]
            time.sleep(2.0)
            self.assertEqual(daemon.read_status()["updated"], last)


@unittest.skipUnless(HAS_FFMPEG and sysinfo.IS_LINUX, "needs ffmpeg and a program that can pretend to be a game")
class FromStartToEnd(EngineTest):
    def test_a_triple_kill_reaches_the_library(self) -> None:
        cfg = self.config()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        cfg["recorder"]["game_poll_interval_sec"] = 1.0
        cfg["autoclip"].update(gsi_enabled=True, gsi_port=port, seconds_before=3)
        save_config(cfg)
        shutil.copy(shutil.which("bash"), self.root / "cs2")  # not sleep: in Ubuntu it no longer works under another name
        # A real CS2 session on the host would keep the round open after our process exits.
        # Give the daemon a private view of /proc, backed by the real child's live proc files.
        proc = self.root / "proc"
        proc.mkdir()
        launcher = self.root / "clipz-test-daemon.py"
        launcher.write_text(
            "from pathlib import Path\n"
            "from functools import partial\n"
            "from clipz import cli, detector\n"
            "detector.GameWatcher = partial(detector.GameWatcher, proc_root=Path(__file__).parent / 'proc')\n"
            "detector._front_window = lambda: None\n"
            "raise SystemExit(cli.main())\n",
            encoding="utf-8",
        )
        with mock.patch.object(daemon, "daemon_command", return_value=[sys.executable, str(launcher), "daemon", "--no-ui"]):
            process = daemon.spawn_daemon()
        game = None
        try:
            def status() -> dict:
                return daemon.read_status() or {}

            self.assertTrue(wait_until(lambda: status().get("recorder", {}).get("state") == "recording", 40))
            game = subprocess.Popen([self.root / "cs2", "-c", "read -r _"], stdin=subprocess.PIPE)
            self.addCleanup(game.stdin.close)
            (proc / str(game.pid)).symlink_to(Path("/proc") / str(game.pid))
            self.assertTrue(wait_until(lambda: (status().get("game") or {}).get("name") == "Counter-Strike 2", 10))
            self.assertEqual(status()["recorder"]["game"], "Counter-Strike 2")
            for kills in range(4):
                send_report(port, cs2(kills=kills))
                time.sleep(1)
            self.assertTrue(wait_until(lambda: status()["autoclip"]["source"]["heard_at"], 5))
            self.assertEqual(ClipDatabase().list_clips(), [], "the round goes on")
            game.kill()
            game.wait()
            [clip] = wait_until(lambda: ClipDatabase().list_clips(), 20)
            self.assertEqual((clip["game"], clip["trigger_type"]), ("Counter-Strike 2", "TripleKill"))
            marks = json.loads(clip["marks"]) if isinstance(clip["marks"], str) else clip["marks"]
            self.assertEqual([label for _at, label in marks], ["Kill", "DoubleKill", "TripleKill"])
            self.assertTrue(all(0 < at < clip["duration_sec"] for at, _label in marks))
            self.assertTrue(wait_until(lambda: status().get("game", 1) is None, 5))
        finally:
            if game and game.poll() is None:
                game.kill()
                game.wait()
            self.assertTrue(daemon.stop_daemon(timeout=30))
            process.wait(timeout=10)


class Wording(EngineTest):
    def test_doctor_report_is_plain_text(self) -> None:
        with mock.patch("clipz.integrations.steam_apps", return_value=[]):
            report = doctor.run_doctor(self.config())
        self.assertIn("Recorder:", report)
        for unwanted in ("·", "—", "→", "sidebar", "game bar"):
            self.assertNotIn(unwanted, report.lower())

    def test_hotkey_names(self) -> None:
        try:
            from clipz.global_shortcuts import HOTKEY_LABELS
        except ImportError:
            self.skipTest("needs PyQt6")
        self.assertEqual(HOTKEY_LABELS["toggle_overlay"], "Open the overlay")
        self.assertFalse(any("game bar" in label.lower() for label in HOTKEY_LABELS.values()))

    def test_spoken_durations(self) -> None:
        for seconds, words in ((0.2, "less than a second"), (1, "1 second"), (28.4, "28 seconds"), (60, "1 minute"), (125, "2 minutes 5 seconds")):
            self.assertEqual(recorder._spoken_duration(seconds), words)

    def test_missing_ffmpeg_is_explained(self) -> None:
        with mock.patch.object(shutil, "which", return_value=None):
            reason = recorder.recorder_unavailable_reason(self.config())
            self.assertTrue(reason)
            with self.assertRaisesRegex(RuntimeError, "ffmpeg was not found"):
                ffbuffer.FFmpegReplayBuffer(self.config()).start()


if __name__ == "__main__":
    unittest.main(verbosity=2)
