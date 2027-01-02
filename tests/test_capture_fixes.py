"""Capture, sound and message handling that only breaks with real programs or broken input."""

from __future__ import annotations

import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from clipz import dbus_wire, ffbuffer, film, qt_capture, sysinfo, tools, win_audio

HAS_MEDIA = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
SILENCE = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]


@unittest.skipUnless(HAS_MEDIA, "needs ffmpeg")
class RealFfmpeg(unittest.TestCase):
    def test_ffmpeg_takes_the_options_for_the_windows_sound_helper(self) -> None:
        second = b"\0" * (48000 * 2 * 2)
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", *win_audio.loopback_input_args(), "-f", "null", "-"]
        done = subprocess.run(cmd, input=second, capture_output=True, timeout=30, check=False)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))

    def test_a_stopped_capture_ends_soon_though_the_picture_never_does(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "seg_0.ts"
            helper = [sys.executable, "-c", "import sys; sys.stdin.read()"]  # like the sound helper: runs until its input closes
            picture = ["-re", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=15"]
            ffmpeg = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *picture, "-c:v", "libx264", "-preset", "ultrafast", str(out)]
            with open(os.devnull, "ab") as log:
                capture = ffbuffer._Capture([helper, ffmpeg], log, helper_sends_all=False)
            time.sleep(1.5)
            self.assertIsNone(capture.poll())
            began = time.monotonic()
            capture.stop()
            self.assertLess(time.monotonic() - began, 5.0)
            self.assertIsNotNone(capture.poll())

    def start_with(self, sounds: list, video: list[str]) -> ffbuffer.FFmpegReplayBuffer:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = {"general": {"staging_dir": tmp.name}, "recorder": {"ffmpeg_encoder": "libx264", "fps": 30}}
        buffer = ffbuffer.FFmpegReplayBuffer(cfg)
        self.addCleanup(buffer.stop)
        with (
            mock.patch.object(ffbuffer, "capture_methods", return_value=["x11grab"]),
            mock.patch.object(ffbuffer, "_video_input", return_value=(video, [])),
            mock.patch.object(ffbuffer, "sound_inputs", return_value=sounds),
            mock.patch.object(ffbuffer, "_log_path", return_value=Path(tmp.name) / "log.txt"),
            mock.patch.object(sysinfo, "IS_MACOS", False),
        ):
            buffer.start()
        return buffer

    def test_recording_goes_on_without_sound_and_says_so(self) -> None:
        picture = ["-re", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30"]
        silent = self.start_with([("default_output", ["-f", "s16le", "-i", "/no/such/device"])], picture)
        self.assertTrue(silent.is_running())
        self.assertEqual(silent.sounds, [])
        self.assertIn("sound", silent.warning)
        heard = self.start_with([("default_output", SILENCE)], picture)
        self.assertEqual((heard.sounds, heard.warning), (["default_output"], ""))

    def test_a_search_for_action_can_be_given_up(self) -> None:
        cancel = threading.Event()
        cancel.set()
        slow = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        began = time.monotonic()
        self.assertFalse(film.finish(slow, cancel, 30.0))
        self.assertLess(time.monotonic() - began, 5.0)
        self.assertIsNotNone(slow.poll())
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=15:duration=3", "-g", "5", str(clip)], check=True)
            self.assertEqual(tools._sample_frames(clip, 3.0, 4, cancel), [])
            self.assertEqual(len(tools._sample_frames(clip, 3.0, 4)), 4)


class Refused(unittest.TestCase):
    def test_refusing_to_share_the_screen_is_not_asked_again(self) -> None:
        capture = mock.Mock()
        capture.poll.return_value = qt_capture.NO_SCREEN
        with tempfile.TemporaryDirectory() as tmp:
            buffer = ffbuffer.FFmpegReplayBuffer({"general": {"staging_dir": tmp}})
            with (
                mock.patch.object(sysinfo, "IS_MACOS", False),
                mock.patch.object(ffbuffer, "ffmpeg_path", return_value="ffmpeg"),
                mock.patch.object(ffbuffer, "capture_methods", return_value=["qt_wayland"]),
                mock.patch.object(ffbuffer, "sound_inputs", return_value=[("default_output", SILENCE)]),
                mock.patch.object(buffer, "_launch", return_value=capture) as launch,
                self.assertRaises(ffbuffer.SharingRefused),
            ):
                buffer.start()
            self.assertEqual(launch.call_count, 1)


@unittest.skipUnless(sysinfo.IS_WINDOWS and os.environ.get("CI"), "needs Windows with a C# compiler")
class WindowsSound(unittest.TestCase):
    def test_the_helper_sends_sound_at_the_speed_of_the_clock(self) -> None:
        helper = win_audio.helper_path()
        self.assertTrue(helper, "the helper could not be built")
        proc = subprocess.Popen([helper, "loopback"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        got = [0]

        def read() -> None:
            while piece := proc.stdout.read1(65536):
                got[0] += len(piece)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            while not got[0] and proc.poll() is None:  # starting .NET takes a moment
                time.sleep(0.01)
            first, began = got[0], time.monotonic()
            time.sleep(5)
            seconds = (got[0] - first) / (48000 * 2 * 2) / (time.monotonic() - began)
            self.assertIsNone(proc.poll())
            self.assertAlmostEqual(seconds, 1.0, delta=0.15)
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
            reader.join(5)
            proc.stdout.close()


class BrokenMessages(unittest.TestCase):
    def test_values_that_reach_past_the_end_are_refused(self) -> None:
        for signature, body in (
            ("s", struct.pack("<I", 50) + b"short\0"),
            ("s", struct.pack("<I", 2) + b"abc"),
            ("as", struct.pack("<I", 400) + b"\0" * 8),
            ("v", b"\x05s"),
            ("g", b"\xff"),
        ):
            with self.subTest(signature=signature, body=body), self.assertRaises(dbus_wire._MALFORMED):
                dbus_wire.unmarshal_body(signature, body)

    def test_good_values_still_arrive(self) -> None:
        for signature, args in (("s", ["héllo"]), ("as", [["a", "bc"]]), ("a{sv}", [{"k": dbus_wire.Variant("u", 7)}]), ("as", [[]])):
            body = dbus_wire.marshal_body(signature, args)
            with self.subTest(signature=signature, args=args):
                self.assertEqual(len(dbus_wire.unmarshal_body(signature, body)), 1)

    @unittest.skipIf(sysinfo.IS_WINDOWS, "needs Unix sockets")
    def test_a_broken_body_costs_one_message(self) -> None:
        ours, theirs = socket.socketpair()
        bad = bytearray(dbus_wire.build_message(dbus_wire.MSG_METHOD_RETURN, serial=1, reply_serial=9, signature="s", args=["abc"]))
        at = bytes(bad).rindex(b"\x03\0\0\0abc")
        bad[at] = 200  # the text says that it is longer than the message
        good = dbus_wire.build_message(dbus_wire.MSG_METHOD_RETURN, serial=2, reply_serial=10, signature="s", args=["fine"])
        with ours, theirs:
            theirs.sendall(bytes(bad) + good)
            first, second = dbus_wire.read_message(ours), dbus_wire.read_message(ours)
            self.assertEqual(first.msg_type, dbus_wire.MSG_ERROR)
            self.assertEqual(second.args, ["fine"])


if __name__ == "__main__":
    unittest.main()
