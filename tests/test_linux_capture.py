"""Clipz's own Linux recorder: when it is used, what it is asked to do, and how the portal shares a screen."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clipz import ffbuffer, linux_capture, qt_capture, recorder, sysinfo
from clipz.dbus_wire import DBusMessage
from clipz.games_live import screen


def config(**settings):
    return {"recorder": {"audio_tracks": ["default_output", "default_input"], "fps": 60, **settings}}


class OnWayland(unittest.TestCase):
    abilities = frozenset({"gl", "nvenc", "kde"})
    installed = ("ffmpeg", "gpu-screen-recorder")

    def setUp(self):
        for patch in (
            mock.patch.object(sysinfo, "IS_LINUX", True),
            mock.patch.object(sysinfo, "IS_WINDOWS", False),
            mock.patch.object(sysinfo, "IS_MACOS", False),
            mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}),
            mock.patch.object(linux_capture, "abilities", side_effect=lambda: self.abilities),
            mock.patch.object(linux_capture, "helper_path", return_value="/opt/clipz-capture"),
            mock.patch.object(shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name in self.installed else None),
            mock.patch.object(qt_capture, "can_capture_wayland", return_value=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)


class Choice(OnWayland):
    def test_own_recorder_comes_before_gsr_where_it_can_encode(self):
        self.assertFalse(recorder.uses_gsr(config()))
        self.assertTrue(recorder.uses_gsr(config(backend="gsr")))
        self.abilities = frozenset({"gl", "kde"})  # AMD and Intel: gpu-screen-recorder encodes on the card, we can't
        self.assertTrue(recorder.uses_gsr(config()))
        self.installed = ("ffmpeg",)
        self.assertFalse(recorder.uses_gsr(config()))
        self.assertIsNone(recorder.recorder_unavailable_reason(config()))

    def test_settings_only_gsr_knows_stay_with_gsr(self):
        self.assertTrue(recorder.uses_gsr(config(codec="av1")))
        self.assertTrue(recorder.uses_gsr(config(audio_tracks=["app:firefox"])))
        self.assertTrue(recorder.uses_gsr(config(audio_tracks=["default_output|default_input"])))

    def test_portal_only_where_the_desktop_has_no_direct_way(self):
        self.assertEqual(ffbuffer.capture_methods(config()), ["own_kde", "qt_wayland"])
        self.assertEqual(ffbuffer.capture_methods(config(capture_target="portal")), ["own_portal", "qt_wayland"])
        self.abilities = frozenset({"gl", "nvenc"})
        self.assertEqual(ffbuffer.capture_methods(config()), ["own_portal", "qt_wayland"])
        self.abilities = frozenset()
        self.assertEqual(ffbuffer.capture_methods(config()), ["qt_wayland"])


class Check(unittest.TestCase):
    def test_an_answer_from_right_after_the_login_is_not_kept(self):
        answers, asked, clock = ["", "gl nvenc\n", "gl nvenc kde\n"], [], [100.0]

        def run(command, **_options):
            asked.append(command)
            return subprocess.CompletedProcess(command, 0, answers[len(asked) - 1], "")

        with (
            mock.patch.object(linux_capture, "_found", {}),
            mock.patch.object(linux_capture, "helper_path", return_value="/opt/clipz-capture"),
            mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "KDE"}),
            mock.patch.object(linux_capture.subprocess, "run", side_effect=run),
            mock.patch.object(linux_capture.time, "monotonic", side_effect=lambda: clock[0]),
        ):
            self.assertEqual(linux_capture.abilities(), frozenset())
            self.assertEqual(linux_capture.abilities(), frozenset())
            self.assertEqual(len(asked), 1)
            clock[0] += 31
            self.assertEqual(linux_capture.abilities(), {"gl", "nvenc"})
            clock[0] += 31
            self.assertEqual(linux_capture.abilities(), {"gl", "nvenc", "kde"})
            clock[0] += 3600
            self.assertIn("kde", linux_capture.abilities())
            self.assertEqual(len(asked), 3)


class Start(OnWayland):
    def test_a_missing_screen_does_not_lead_to_a_question(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ffbuffer, "ffmpeg_path", return_value="ffmpeg"):
            buffer = ffbuffer.FFmpegReplayBuffer(config(capture_target="DP-9", replay_storage="disk"))
            buffer.staging_dir = Path(folder)
            gone = mock.Mock(poll=mock.Mock(return_value=linux_capture.NOT_CONNECTED))
            with mock.patch.object(buffer, "_launch", return_value=gone) as launch:
                self.assertRaisesRegex(RuntimeError, "DP-9 is not connected", buffer.start)
            self.assertEqual([call.args[0] for call in launch.call_args_list], ["own_kde"])


class Commands(OnWayland):
    def test_helper_encodes_and_ffmpeg_only_copies(self):
        helper, ffmpeg = ffbuffer.build_capture_commands(config(quality="12000"), Path("ring"), "own_kde")
        self.assertEqual(helper[0], "/opt/clipz-capture")
        self.assertEqual(helper[helper.index("--kbps") + 1], "12000")
        self.assertEqual([helper[i + 1] for i, word in enumerate(helper) if word == "--sound"], ["default_output", "default_input"])
        self.assertNotIn("--raw", helper)
        self.assertNotIn("--screen", helper)
        self.assertEqual(ffmpeg[ffmpeg.index("-c:v") + 1], "copy")

    def test_options(self):
        cfg = config(
            capture_target="DP-2", codec="hevc", gpu_eco_mode="eco", capture_cursor=False, resolution="1280x720",
            audio_tracks=["device:some.monitor"],
        )  # fmt: skip
        command = linux_capture.build_command(cfg, "own_kde")
        for pair in (["--screen", "DP-2"], ["--effort", "1"], ["--size", "1280x720"], ["--sound", "some.monitor"], ["--fps", "30"]):
            self.assertIn(pair[1], command[command.index(pair[0]) + 1])
        self.assertIn("--hevc", command)
        self.assertIn("--no-cursor", command)
        self.assertIn("--quality", command)

    def test_without_its_encoder_ffmpeg_gets_plain_pixels(self):
        self.abilities = frozenset({"gl", "kde"})
        with mock.patch.object(ffbuffer, "choose_video_encoder", return_value="libx264"):
            helper, ffmpeg = ffbuffer.build_capture_commands(config(), Path("ring"), "own_kde")
        self.assertIn("--raw", helper)
        self.assertEqual(ffmpeg[ffmpeg.index("-c:v") + 1], "libx264")
        self.assertEqual(ffmpeg[ffmpeg.index("-fps_mode") + 1], "vfr")

    def test_cues_watch_through_the_own_recorder(self):
        [(helper, _source, _filters)] = screen._ways(config())
        self.assertIn("--raw", helper)
        self.assertNotIn("--sound", helper)
        self.abilities = frozenset({"gl", "nvenc"})  # would ask the user a second time
        self.assertEqual(screen._ways(config()), [])


class Ring(OnWayland):
    def test_ring_lives_in_memory_only_with_plenty_of_room(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder}):
            buffer = ffbuffer.FFmpegReplayBuffer({**config(), "general": {"staging_dir": f"{folder}/disk"}})
            with mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=10**12)):
                self.assertEqual(buffer._ring_folder(), Path(folder, "clipz", "buffer"))
            with mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=10**7)):
                self.assertEqual(buffer._ring_folder(), Path(folder, "disk", "buffer"))
            buffer.cfg["recorder"]["replay_storage"] = "disk"
            self.assertEqual(buffer._ring_folder(), Path(folder, "disk", "buffer"))


class FakeBus:
    """Answers like a portal. `refused` is the call to which the user says no."""

    unique_name = ":1.7"
    closed = False

    def __init__(self, refused=""):
        self.calls, self.refused = [], refused

    def add_signal_handler(self, handler, _rule):
        self.handler = handler

    def call(self, _to, _path, _interface, member, _signature="", args=(), **_more):
        if member == "Get":
            return [{"AvailableCursorModes": 3, "version": 5}[args[1]]]
        self.calls.append((member, args))
        request = f"/org/freedesktop/portal/desktop/request/1_7/{args[-1]['handle_token'].value}"
        result = {
            "CreateSession": {"session_handle": "/session/1"},
            "Start": {"streams": [(42, {})], "restore_token": "next"},
        }.get(member, {})
        # Real portals may answer before the call returns.
        self.handler(DBusMessage(4, 1, path=request, member="Response", args=[int(member == self.refused), result]))
        return [request]


class Portal(unittest.TestCase):
    def share(self, bus):
        with mock.patch.object(linux_capture, "SessionBus", return_value=bus):
            return linux_capture._Portal().share(cursor=True, remembered="before", remember=True)

    def test_screen_is_shared_and_remembered(self):
        bus = FakeBus()
        self.assertEqual(self.share(bus), (42, "next"))
        wishes = bus.calls[1][1][-1]
        self.assertEqual((wishes["restore_token"].value, wishes["persist_mode"].value, wishes["cursor_mode"].value), ("before", 2, 2))

    def test_no_means_no(self):
        with self.assertRaises(linux_capture._Refused):
            self.share(FakeBus("Start"))


@unittest.skipUnless(linux_capture.helper_path() and "nvenc" in linux_capture.abilities(), "needs the built recorder and an NVIDIA card")
class RealRecorder(unittest.TestCase):
    def test_test_picture_becomes_video(self):
        for options, codec in (([], "h264"), (["--hevc"], "hevc"), (["--raw"], "rawvideo")):
            with tempfile.TemporaryDirectory() as folder, self.subTest(codec=codec):
                video = Path(folder, "test.mkv")
                with video.open("wb") as out:
                    command = [str(linux_capture.helper_path()), "--test", "--fps", "10", "--size", "640x360", *options]
                    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out) as program:  # ends with its input
                        self.assertEqual(program.wait(timeout=30), 0)
                shown = subprocess.run(
                    ["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=codec_name,width,nb_read_packets", "-of",
                     "csv=p=0", str(video)], capture_output=True, text=True, check=True,
                )  # fmt: skip
                self.assertEqual((shown.stdout.strip(), shown.stderr), (f"{codec},640,40", ""))


if __name__ == "__main__":
    unittest.main()
