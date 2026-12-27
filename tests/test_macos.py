"""The macOS side of the engine. Most of it runs on any system against stand-ins, the rest needs a real Mac."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from clipz import autoclip, autostart, config, daemon, detector, doctor, ffbuffer, macos, recorder, sysinfo, tools
from clipz.tools import probe_media
from tests.test_engine import HAS_FFMPEG, ROOT, EngineTest, wait_until

try:
    from PyQt6 import QtCore, QtGui
except ImportError:
    QtCore = QtGui = None

ON_A_MAC = sys.platform == "darwin"

# Stands in for packaging/macos/clipz-audio.swift: the same commands and exit codes, with a test picture.
FAKE_HELPER = """\
#!/bin/sh
case "$1" in
status)
    echo "{\\"screen\\": ${FAKE_SCREEN:-true}, \\"microphone\\": \\"${FAKE_MICROPHONE:-allowed}\\", \\"microphones\\": [{\\"name\\": \\"Desk Mic\\"}]}" ;;
allow)
    echo "$2" >> "$FAKE_LOG" ;;
capture)
    echo "$@" >> "$FAKE_LOG"
    echo "clipz-audio: ${FAKE_NOTE:-recording}" >&2
    [ -n "$FAKE_EXIT" ] && exit "$FAKE_EXIT"
    ffmpeg -v error -nostdin -re -f lavfi -i testsrc=size=320x180:rate=30 -re -f lavfi -i sine=sample_rate=48000 \\
        -map 0 -map 1 -c:v libx264 -preset ultrafast -tune zerolatency -g 60 -pix_fmt yuv420p -c:a pcm_f32le -ac 2 -f matroska - &
    cat > /dev/null
    kill $! ;;
esac
"""


class PretendMac(EngineTest):
    """Runs the macOS code paths on any system that has a shell."""

    def setUp(self) -> None:
        super().setUp()
        if sys.platform == "win32":
            self.skipTest("the stand-ins are shell scripts")
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.log = self.root / "helper.log"
        self.home = self.root / "home"
        self.home.mkdir()
        self.script(macos.HELPER, FAKE_HELPER)
        self.start(mock.patch.dict(os.environ, {
            "PATH": f"{self.tools}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.home), "FAKE_LOG": str(self.log),
        }))  # fmt: skip
        self.start(mock.patch.multiple(sysinfo, IS_MACOS=True, IS_LINUX=False, IS_WINDOWS=False))
        self.start(mock.patch.object(macos, "version", return_value=(15, 5)))
        self.start(mock.patch.object(sysinfo, "list_pids", return_value=[]))
        self.screen_access = self.start(mock.patch.object(macos, "_screen_access", return_value=True))
        self.start(mock.patch.multiple(macos, _asked_for_screen=False, _fresh_answer=(float("-inf"), False)))

    def start(self, patch):
        self.addCleanup(patch.stop)
        return patch.start()

    def script(self, name: str, text: str) -> Path:
        file = self.tools / name
        file.write_text(text, encoding="utf-8")
        file.chmod(0o755)
        return file

    def mac_config(self, **settings: object) -> dict:
        return self.config(**{"ffmpeg_input": "", "audio_tracks": ["default_output", "default_input"], **settings})


class Commands(PretendMac):
    def test_helper_gets_what_the_settings_say(self) -> None:
        cfg = self.mac_config(
            capture_target="2", fps=30, resolution="1920x1080", quality="high", capture_cursor=False, mac_mic_device="Desk Mic"
        )
        helper, ffmpeg = ffbuffer.build_capture_commands(cfg, self.root, "screencapturekit")
        self.assertEqual(
            " ".join(helper[1:]),
            "capture --display 2 --fps 30 --max-size 1920x1080 --bitrate 14000 --no-cursor --system-audio --microphone Desk Mic",
        )
        line = " ".join(ffmpeg)
        self.assertIn("-f matroska -i pipe:0 -map 0:v:0 -map 0:a? -c:v copy", line)
        self.assertIn(f"-segment_wrap {6 // ffbuffer.SEGMENT_SECONDS + 3}", line)

        silent = ffbuffer.build_helper_command(self.mac_config(audio_tracks=[], capture_target="screen"))
        self.assertEqual(silent[silent.index("--display") + 1], "1")
        self.assertEqual(silent[silent.index("--max-size") + 1], "4096x2304", "bigger pictures do not fit into H.264")
        self.assertFalse({"--system-audio", "--microphone", "--no-cursor"} & set(silent))

    def test_ffmpeg_alone_can_capture_too(self) -> None:
        cfg = self.mac_config(capture_target="2", capture_method="avfoundation", mac_system_audio="BlackHole 2ch")
        self.assertEqual(ffbuffer.capture_methods(cfg), ["avfoundation"])
        (command,) = ffbuffer.build_capture_commands(cfg, self.root, "avfoundation")
        line = " ".join(command)
        self.assertIn("-f avfoundation -capture_cursor 1 -framerate 30 -pixel_format nv12 -i Capture screen 1:none", line)
        self.assertIn("-f avfoundation -i :BlackHole 2ch", line)
        self.assertIn("-f avfoundation -i :default", line)
        self.assertIn("-map 0:v:0 -map 1:a:0 -map 2:a:0", line)
        self.assertIn("setparams=range=tv:color_primaries=bt709", line)

    def test_old_systems_do_without_the_helper(self) -> None:
        self.assertEqual(ffbuffer.capture_methods(self.mac_config()), ["screencapturekit", "avfoundation"])
        with mock.patch.object(macos, "version", return_value=(12, 7)):
            self.assertEqual(ffbuffer.capture_methods(self.mac_config()), ["avfoundation"])

    def test_audio_device_listing(self) -> None:
        listing = textwrap.dedent("""\
            [AVFoundation indev @ 0x7f] AVFoundation video devices:
            [AVFoundation indev @ 0x7f] [0] FaceTime HD Camera
            [AVFoundation indev @ 0x7f] [1] Capture screen 0
            [AVFoundation indev @ 0x7f] AVFoundation audio devices:
            [AVFoundation indev @ 0x7f] [0] MacBook Pro Microphone
            [AVFoundation indev @ 0x7f] [1] BlackHole 2ch [uid:BlackHole2ch_UID]
            [in#0 @ 0x7f] Error opening input: Input/output error
        """)
        devices = ffbuffer.parse_avfoundation_audio_devices(listing)
        self.assertEqual(devices, ["MacBook Pro Microphone", "BlackHole 2ch"])
        self.assertEqual(ffbuffer.pick_system_audio_device(devices), "BlackHole 2ch")

    def test_process_arguments(self) -> None:
        raw = (3).to_bytes(4, sys.byteorder) + b"/usr/bin/python3\0\0\0\0python3\0-m\0caf\xc3\xa9\0HOME=/Users/x\0"
        self.assertEqual(macos.parse_process_arguments(raw), ["python3", "-m", "café"])


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class CaptureThroughTheHelper(PretendMac):
    def buffer(self, **settings: object) -> ffbuffer.FFmpegReplayBuffer:
        buffer = ffbuffer.FFmpegReplayBuffer(self.mac_config(**settings))
        self.addCleanup(buffer.stop)
        return buffer

    def test_buffer_clip_and_recording(self) -> None:
        buffer = self.buffer()
        buffer.start()
        self.assertEqual((buffer.method, buffer.warning), ("screencapturekit", ""))
        self.assertIsNone(buffer.toggle_recording())
        time.sleep(9)
        clip = buffer.save()
        media = probe_media(clip)
        self.assertGreater(media.duration_sec, 5.0)
        self.assertLess(media.duration_sec, 14.0)
        self.assertEqual(media.audio_tracks, 1)
        recording = ffbuffer.finish_recording(buffer.toggle_recording())
        self.assertGreater(probe_media(recording).duration_sec, 5.0)
        helper = buffer.proc._helper
        buffer.stop()
        self.assertIsNotNone(helper.poll(), "nothing may keep recording")

    def test_what_ends_a_capture_is_told(self) -> None:
        buffer = self.buffer()
        with mock.patch.dict(os.environ, FAKE_EXIT=str(macos.HELPER_NO_PERMISSION)):
            with self.assertRaisesRegex(macos.PermissionNeeded, "System Settings"):
                buffer.start()
        buffer = self.buffer(capture_target="1")
        buffer.start()
        buffer.proc._helper.kill()
        self.assertTrue(wait_until(lambda: not buffer.is_running(), 5))
        self.assertTrue(buffer.stop_reason())

        class Ended:
            def poll(self) -> int:
                return macos.HELPER_STOPPED_BY_USER

            def stop(self) -> None:
                pass

        buffer.stop()
        buffer.proc = Ended()
        self.assertIn("macOS menu bar", buffer.stop_reason())
        buffer.stop()
        self.assertTrue(buffer.stopped_by_user)

    def test_ffmpeg_takes_over_when_the_helper_fails(self) -> None:
        buffer = self.buffer()
        real = ffbuffer._video_input
        test_picture = (["-re", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30"], [])
        with (
            mock.patch.dict(os.environ, FAKE_EXIT="1"),
            mock.patch.object(ffbuffer, "_video_input", lambda method, cfg: test_picture if method == "avfoundation" else real(method, cfg)),
            mock.patch.object(ffbuffer, "_audio_inputs", return_value=([], 0)),
        ):
            buffer.start()
        self.assertEqual(buffer.method, "avfoundation")


class Permissions(PretendMac):
    def test_missing_screen_permission_is_said_plainly(self) -> None:
        self.screen_access.return_value = False
        with mock.patch.dict(os.environ, FAKE_SCREEN="false"):
            buffer = ffbuffer.FFmpegReplayBuffer(self.mac_config())
            with self.assertRaises(macos.PermissionNeeded) as raised:
                buffer.start()
            text = str(raised.exception)
            self.assertIn("System Settings, Privacy & Security, Screen & System Audio Recording", text)
            self.assertNotIn("\n", text)
            self.assertEqual([call.args[0] for call in self.screen_access.call_args_list].count("CGRequestScreenCaptureAccess"), 1)
            with self.assertRaises(macos.PermissionNeeded):
                buffer.start()
            asked = [call.args[0] for call in self.screen_access.call_args_list].count("CGRequestScreenCaptureAccess")
            self.assertEqual(asked, 1, "macOS shows its prompt once, not every few seconds")
            with self.assertRaises(macos.PermissionNeeded):
                recorder.take_screenshot(self.mac_config())
        self.assertFalse(buffer.is_running())
        self.assertIsNone(recorder.recorder_unavailable_reason(self.mac_config()), "the recorder can start as soon as it is allowed")

    def test_a_new_process_sees_a_permission_first(self) -> None:
        self.screen_access.return_value = False
        with mock.patch.dict(os.environ, FAKE_SCREEN="true"):
            self.assertTrue(macos.screen_allowed())
            macos.require_screen_access()

    def test_recording_goes_on_without_the_microphone(self) -> None:
        buffer = ffbuffer.FFmpegReplayBuffer(self.mac_config())
        with mock.patch.dict(os.environ, FAKE_MICROPHONE="undecided"):
            cfg = buffer._with_allowed_microphone()
        self.assertEqual(cfg["recorder"]["audio_tracks"], ["default_output"])
        self.assertIn("Microphone", buffer.warning)
        self.assertTrue(wait_until(self.log.exists, 5), "macOS must be told to ask")
        self.assertEqual(self.log.read_text(encoding="utf-8").strip(), "microphone")
        self.assertEqual(buffer.restart_reason(), "", "not before it is time to look again")
        buffer._microphone_check_at = 0.0
        with mock.patch.dict(os.environ, FAKE_MICROPHONE="denied"):
            self.assertEqual(buffer.restart_reason(), "")
        buffer._microphone_check_at = 0.0
        self.assertEqual(buffer.restart_reason(), "the microphone is allowed now")

    def test_loud_moments_wait_for_the_microphone(self) -> None:
        engine = autoclip.AutoClipEngine(self.mac_config(), on_trigger=lambda *_: None)
        stop = threading.Event()
        stop.set()
        with mock.patch.dict(os.environ, FAKE_MICROPHONE="denied"):
            self.assertFalse(engine._microphone_allowed(stop))
        self.assertIn("Microphone", engine.status()["audio"]["error"])
        self.assertTrue(engine._microphone_allowed(stop))
        self.assertEqual(engine.status()["audio"]["error"], "")


class Desktop(PretendMac):
    def app(self, name: str, **info: str) -> str:
        contents = self.root / "Applications" / f"{name}.app" / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        return str(contents / "MacOS" / name)

    def in_front(self, image: str, shown: str, **aliases: str) -> detector.DetectedContext:
        cfg = self.mac_config()
        cfg["naming"]["game_aliases"].update(aliases)
        with (
            mock.patch.object(macos, "front_app", return_value=(4321, shown)),
            mock.patch.object(macos, "process_path", return_value=image),
            mock.patch.object(sysinfo, "list_pids", return_value=[]),
        ):
            return detector.detect_active_context(cfg)

    def test_apps_are_told_from_games(self) -> None:
        stray = self.app("Stray", CFBundleName="Stray", CFBundleIdentifier="com.annapurna.stray", LSApplicationCategoryType="public.app-category.adventure-games")
        music = self.app("Tidal", CFBundleName="TIDAL", CFBundleIdentifier="com.tidal.desktop", LSApplicationCategoryType="public.app-category.music")
        dialog = self.app("UserNotificationCenter", CFBundleName="UserNotificationCenter", CFBundleIdentifier="com.apple.UserNotificationCenter")
        launcher = self.app("Battle.net", CFBundleName="Battle.net", LSApplicationCategoryType="public.app-category.games")
        apex = self.app("Apex", CFBundleName="r5apex")
        for image, shown, name, is_game in (
            (stray, "Stray", "Stray", True),
            (apex, "r5apex", "Apex Legends", True),
            ("/opt/crossover/wine64-preloader", "r5apex.exe", "Apex Legends", True),
            ("/opt/crossover/wine64-preloader", "Balatro.exe", "Balatro", True),
            ("/opt/crossover/wine64-preloader", "steam.exe", "Desktop", False),
            (music, "TIDAL", "Desktop", False),
            (dialog, "UserNotificationCenter", "Desktop", False),
            (launcher, "Battle.net", "Desktop", False),
        ):
            context = self.in_front(image, shown)
            self.assertEqual((context.game_name, context.is_game), (name, is_game), shown)
        self.assertEqual(self.in_front(music, "TIDAL", tidal="Karaoke").game_name, "Karaoke")

    def test_nothing_in_front(self) -> None:
        with mock.patch.object(macos, "front_app", return_value=None), mock.patch.object(sysinfo, "list_pids", return_value=[]):
            context = detector.detect_active_context(self.mac_config())
        self.assertEqual((context.game_name, context.is_game), ("Desktop", False))

    def test_steam_games_are_found_by_their_folder(self) -> None:
        steam = self.home / "Library" / "Application Support" / "Steam"
        game = steam / "steamapps" / "common" / "Dota 2 Beta"
        game.mkdir(parents=True)
        (steam / "steamapps" / "appmanifest_570.acf").write_text(
            '"AppState"\n{\n  "appid" "570"\n  "name" "Dota 2"\n  "installdir" "Dota 2 Beta"\n  "StateFlags" "4"\n}\n', encoding="utf-8"
        )
        self.assertIn(steam, detector.steam_root_candidates())
        image = str(game / "game" / "dota.app" / "Contents" / "MacOS" / "dota2").replace("Dota 2 Beta", "dota 2 beta")
        with (
            mock.patch.object(sysinfo, "list_pids", return_value=[1, 77]),
            mock.patch.object(sysinfo, "process_image_path", side_effect={1: "/sbin/launchd", 77: image}.get),
        ):
            context = detector.detect_running_steam_game(proc_root=self.root / "no-proc")
        self.assertEqual((context.game_name, context.steam_app_id, context.is_game), ("Dota 2", "570", True))

    def test_folders(self) -> None:
        for name in ("CONFIG_HOME", "DATA_HOME", "CACHE_HOME", "RUNTIME_DIR"):
            self.assertEqual(config.config_dir().is_relative_to(self.root), True, "XDG folders win")
            os.environ.pop(f"XDG_{name}")
        library = self.home / "Library"
        with mock.patch.multiple(config, IS_MACOS=True, IS_WINDOWS=False):
            self.assertEqual(config.config_dir(), library / "Application Support" / "Clipz")
            self.assertEqual(config.data_dir(), library / "Application Support" / "Clipz" / "data")
            self.assertEqual(config.cache_dir(), library / "Caches" / "Clipz")
            self.assertEqual(config.runtime_dir(), library / "Application Support" / "Clipz" / "run")

    def test_login_item(self) -> None:
        self.assertFalse(autostart.is_enabled())
        autostart.set_enabled(True)
        file = self.home / "Library" / "LaunchAgents" / "io.github.cwnts.clipz.plist"
        self.assertTrue(autostart.is_enabled())
        agent = plistlib.loads(file.read_bytes())
        self.assertEqual(agent["ProgramArguments"], autostart.launch_command())
        self.assertEqual((agent["Label"], agent["RunAtLoad"]), ("io.github.cwnts.clipz", True))
        self.assertNotIn("KeepAlive", agent, "quitting Clipz must be possible")
        autostart.set_enabled(False)
        self.assertFalse(file.exists())
        autostart.set_enabled(False)

    def test_notifications_cannot_run_script(self) -> None:
        said = self.root / "said.txt"
        self.script("osascript", f'#!/bin/sh\nfor last; do :; done\nprintf "%s" "$last" > "{said}"\n')
        tools.notify("Clip saved", 'Ace" & (do shell script "x") & "')
        self.assertEqual(said.read_text(encoding="utf-8"), 'Ace" & (do shell script "x") & "')

    def test_screenshot(self) -> None:
        self.script("screencapture", '#!/bin/sh\necho "$@" >> "$FAKE_LOG"\nfor last; do :; done\nprintf png > "$last"\n')
        file = self.root / "shot.png"
        macos.screenshot(file, display=2, cursor=False)
        self.assertTrue(file.is_file())
        self.assertEqual(self.log.read_text(encoding="utf-8").strip(), f"-x -D 2 -t png {file}")
        self.script("screencapture", "#!/bin/sh\necho 'could not create image' >&2\nexit 1\n")
        with self.assertRaisesRegex(RuntimeError, "could not create image"):
            macos.screenshot(self.root / "other.png")

    @unittest.skipUnless(QtGui, "needs PyQt6")
    def test_hotkey_translation(self) -> None:
        from clipz.global_shortcuts import global_shortcut_problem, mac_hotkey
        from clipz.macos_hotkeys import _US_KEYS, COMMAND, CONTROL, OPTION, SHIFT

        for sequence, expected in {
            "Meta+Alt+S": (1, CONTROL | OPTION),
            "Meta+Alt+Shift+S": (1, CONTROL | OPTION | SHIFT),
            "Ctrl+,": (43, COMMAND),
            "Alt+F10": (109, OPTION),
            "F5": (96, 0),
            "Ctrl+Space": (49, COMMAND),
            "Meta+Left": (123, CONTROL),
            "Ctrl+K, Ctrl+S": None,
        }.items():
            self.assertEqual(mac_hotkey(sequence, _US_KEYS), expected, sequence)
        self.assertIn("Command, Option or Control", global_shortcut_problem("S"))


@unittest.skipUnless(ON_A_MAC, "needs a Mac")
class OnARealMac(EngineTest):
    def test_processes(self) -> None:
        own = os.getpid()
        self.assertIn(own, sysinfo.list_pids())
        self.assertTrue(Path(sysinfo.process_image_path(own)).is_file())
        child = subprocess.Popen(["/bin/sleep", "20"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertTrue(wait_until(lambda: sysinfo.process_argv(child.pid) == ["/bin/sleep", "20"], 5), sysinfo.process_argv(child.pid))
        self.assertEqual(sysinfo.process_image_path(child.pid), "/bin/sleep")
        self.assertIsNone(sysinfo.process_argv(2**22 + 5))
        self.assertEqual(sysinfo.process_image_path(2**22 + 5), "")

    def test_looking_for_the_game_is_cheap(self) -> None:
        cfg = self.config()
        detector.detect_active_context(cfg)
        began = time.process_time()
        for _ in range(5):
            self.assertIsInstance(detector.detect_active_context(cfg).game_name, str)
        self.assertLess((time.process_time() - began) / 5, 0.1)

    def test_finder_is_no_game(self) -> None:
        bundle = macos.app_bundle("/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder")
        self.assertEqual((bundle.bundle_id, bundle.is_game), ("com.apple.finder", False))

    def test_displays_and_versions(self) -> None:
        self.assertGreaterEqual(macos.version(), (12, 0))
        displays = macos.displays()
        if displays:
            self.assertTrue(displays[0]["main"])
            self.assertGreater(displays[0]["width"], 0)
        self.assertIn(macos.microphone_state(), {"allowed", "denied", "undecided"})
        self.assertIsInstance(macos.screen_allowed(), bool)

    def test_login_item_is_a_valid_property_list(self) -> None:
        with mock.patch.dict(os.environ, HOME=str(self.root)):
            autostart.set_enabled(True)
            result = subprocess.run(["plutil", "-lint", str(autostart.autostart_path())], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_doctor_report(self) -> None:
        report = doctor.run_doctor(self.config(ffmpeg_input=""))
        self.assertIn("macOS", report)
        self.assertIn("Screen recording:", report)
        self.assertIn("Microphone:", report)

    @unittest.skipUnless(QtCore, "needs PyQt6")
    def test_hotkeys_and_their_conflicts(self) -> None:
        # Another process holds one of the keys, the way another app would.
        script = textwrap.dedent("""\
            import sys
            from PyQt6 import QtCore, QtGui
            from clipz.global_shortcuts import MacHotkeyBackend
            app = QtGui.QGuiApplication(sys.argv)
            backend = MacHotkeyBackend()
            states = backend.apply(dict(pair.split("=") and (pair.split("=")[0], ("", pair.split("=")[1])) for pair in sys.argv[1:]))
            print(" ".join(f"{name}={state.status}" for name, state in states.items()), flush=True)
            print(" | ".join(state.detail for state in states.values()), flush=True)
            QtCore.QTimer.singleShot(8000, app.quit)
            app.exec()
            backend.release()
        """)

        def holder(*keys: str) -> subprocess.Popen[str]:
            process = subprocess.Popen([sys.executable, "-c", script, *keys], stdout=subprocess.PIPE, text=True, cwd=ROOT)
            self.addCleanup(process.stdout.close)
            self.addCleanup(process.wait)
            self.addCleanup(process.kill)
            return process

        # Not F14 or F15: macOS itself uses those for the brightness, with most modifiers.
        first = holder("save=Meta+Alt+Shift+F13", "own=Ctrl+Meta+Alt+F16")
        self.assertEqual(first.stdout.readline().strip(), "save=active own=active", first.stdout.readline())
        second = holder("save=Meta+Alt+Shift+F13", "other=Meta+Alt+Shift+F17")
        self.assertEqual(second.stdout.readline().strip(), "save=conflict other=active", second.stdout.readline())

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_the_screen_is_really_recorded(self) -> None:
        if not (macos.screen_allowed() and macos.displays()):
            self.skipTest("this Mac does not let the tests record its screen")
        cfg = self.config(ffmpeg_input="", ffmpeg_encoder="auto", quality="4000")
        for method in ffbuffer.capture_methods(cfg):
            with self.subTest(method=method):
                cfg["recorder"].update(capture_method=method, audio_tracks=["default_output"] if method == "screencapturekit" else [])
                buffer = ffbuffer.FFmpegReplayBuffer(cfg)
                self.addCleanup(buffer.stop)
                buffer.start()
                self.assertEqual(buffer.method, method)
                time.sleep(8)
                clip = probe_media(buffer.save(4))
                buffer.stop()
                self.assertGreater(clip.duration_sec, 2.0, ffbuffer._tail_of_log(30))
                self.assertGreater(clip.width, 300)
        shot = recorder.take_screenshot(cfg)
        self.assertGreater(probe_media(shot).width, 300)

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_nothing_keeps_recording_after_a_crash(self) -> None:
        if not (shutil.which(macos.HELPER) and macos.screen_allowed() and macos.displays()):
            self.skipTest("needs the helper and permission to record the screen")
        cfg = self.config(ffmpeg_input="")
        config.save_config(cfg)
        process = daemon.spawn_daemon()
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertTrue(wait_until(lambda: ((daemon.read_status() or {}).get("recorder") or {}).get("state") == "recording", 40))
        time.sleep(3)
        own = [
            pid for pid in sysinfo.list_pids()
            if any(str(self.root) in part for part in sysinfo.process_argv(pid) or []) or self._child_helper(pid, process.pid)
        ]  # fmt: skip
        self.assertGreaterEqual(len(own), 2, "the helper and ffmpeg")
        process.kill()
        process.wait()
        self.assertTrue(wait_until(lambda: not any(sysinfo.process_image_path(pid) for pid in own), 10), own)

    @staticmethod
    def _child_helper(pid: int, parent: int) -> bool:
        if Path(sysinfo.process_image_path(pid)).name != macos.HELPER:
            return False
        answer = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, check=False)
        return answer.stdout.strip() == str(parent)


if __name__ == "__main__":
    unittest.main(verbosity=2)
