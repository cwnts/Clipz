import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clipz import ffbuffer


class Staging(unittest.TestCase):
    def test_silent_remux_failure_keeps_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            stream = Path(folder) / "Recording_test.ts"
            stream.write_bytes(b"original")
            failed = subprocess.CompletedProcess([], 1, "", "")
            with mock.patch.object(ffbuffer, "_run_quiet", return_value=failed):
                self.assertEqual(ffbuffer.finish_recording(stream), stream)
            self.assertEqual(stream.read_bytes(), b"original")

    def test_recordings_started_in_same_second_do_not_append_to_each_other(self):
        with tempfile.TemporaryDirectory() as folder:
            buffer = ffbuffer.FFmpegReplayBuffer({"general": {"staging_dir": folder}})
            piece = Path(folder) / "piece.ts"
            piece.write_bytes(b"x" * 188)
            with mock.patch.object(buffer, "is_running", return_value=True), \
                    mock.patch.object(buffer, "_segments", return_value=[piece]), \
                    mock.patch.object(ffbuffer.time, "strftime", return_value="stamp"):
                buffer.toggle_recording()
                first = buffer.stop_recording()
                buffer.toggle_recording()
                second = buffer.stop_recording()
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_bytes(), piece.read_bytes())

    def test_simultaneous_replays_have_separate_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            buffer = ffbuffer.FFmpegReplayBuffer({"general": {"staging_dir": folder}})
            piece = Path(folder) / "piece.ts"
            piece.write_bytes(b"x" * 188)
            with mock.patch.object(buffer, "is_running", return_value=True), \
                    mock.patch.object(buffer, "_segments", return_value=[piece]), \
                    mock.patch.object(ffbuffer.time, "time", return_value=1), \
                    mock.patch.object(ffbuffer.time, "strftime", return_value="stamp"), \
                    mock.patch.object(ffbuffer, "_to_mp4", return_value=""):
                self.assertNotEqual(buffer.save(), buffer.save())

    def test_competing_save_cannot_overwrite_another_clip(self):
        from clipz import namer

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.mp4"
            source.write_bytes(b"second")
            cfg = {"general": {"clips_dir": folder, "filename_template": "clip"}}
            first = namer.build_clip_path(cfg, game_name="Game")
            first.write_bytes(b"first")
            second = first.with_name("clip_1.mp4")
            with mock.patch.object(namer, "build_clip_path", side_effect=[first, second]):
                saved = namer.move_and_name_clip(source, cfg, game_name="Game")
            self.assertEqual(first.read_bytes(), b"first")
            self.assertEqual(saved.read_bytes(), b"second")
