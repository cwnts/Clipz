"""The editor's engine: cutting, time in the finished clip, remembering an edit, and real exports with ffmpeg."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipz import edit as editing
from clipz.edit import Caption, Edit, Music, Output, Part
from clipz.tools import probe_media


def _ranges(edit: Edit) -> list[tuple[float, float]]:
    return [(round(part.start, 3), round(part.end, 3)) for part in edit.parts]


class CuttingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.edit = Edit(60.0)

    def test_a_new_edit_keeps_the_whole_clip(self) -> None:
        self.assertEqual(_ranges(self.edit), [(0.0, 60.0)])
        self.assertTrue(self.edit.untouched())
        self.assertEqual(self.edit.to_json(), "")
        self.assertEqual(self.edit.gaps(), [])

    def test_splitting_and_removing(self) -> None:
        self.assertTrue(self.edit.split(20))
        self.assertTrue(self.edit.split(30))
        self.assertFalse(self.edit.split(30.05), "too close to the cut before")
        self.assertTrue(self.edit.remove(1))
        self.assertEqual(_ranges(self.edit), [(0, 20), (30, 60)])
        self.assertEqual(self.edit.gaps(), [(20, 30)])
        self.assertAlmostEqual(self.edit.length(), 50)
        self.assertFalse(self.edit.split(25), "nothing to split in a removed area")
        self.assertTrue(self.edit.restore(25))
        self.assertEqual(self.edit.gaps(), [])

    def test_the_last_part_always_stays(self) -> None:
        self.assertFalse(self.edit.remove(0))
        self.assertEqual(len(self.edit.parts), 1)

    def test_start_and_end_here(self) -> None:
        self.edit.start_at(10)
        self.edit.end_at(40)
        self.assertEqual(_ranges(self.edit), [(10, 40)])
        self.edit.start_at(5)  # further to the left brings that part back
        self.assertEqual(_ranges(self.edit), [(5, 40)])
        self.edit.start_at(50)  # behind everything that was kept: keep what follows
        self.assertEqual(_ranges(self.edit), [(50, 60)])
        self.edit.end_at(20)
        self.assertEqual(_ranges(self.edit), [(0, 20)])

    def test_edges_stop_at_their_neighbours(self) -> None:
        self.edit.split(20)
        self.edit.split(30)
        self.edit.remove(1)
        self.assertEqual(self.edit.move_edge(0, "end", 45), 30)
        self.assertEqual(self.edit.move_edge(1, "start", 10), 30)
        self.assertAlmostEqual(self.edit.move_edge(0, "start", 45), 30 - editing.MIN_PART)
        self.assertEqual(self.edit.move_edge(1, "end", 99), 60)

    def test_restoring_the_beginning(self) -> None:
        self.edit.start_at(12)
        self.assertTrue(self.edit.restore(3))
        self.assertEqual(_ranges(self.edit), [(0, 60)])

    def test_keeping_only_the_plays(self) -> None:
        self.assertTrue(self.edit.keep_only([10, 13, 40]))
        self.assertEqual(_ranges(self.edit), [(6, 15.5), (36, 42.5)])
        self.assertTrue(self.edit.keep_only([1, 59.5]))
        self.assertEqual(_ranges(self.edit), [(0, 3.5), (55.5, 60)])
        self.assertFalse(self.edit.keep_only([]))

    def test_slow_motion_around_a_play(self) -> None:
        self.assertTrue(self.edit.slow_down(30))
        self.assertEqual([part.speed for part in self.edit.parts], [1.0, 0.5, 1.0])
        self.assertAlmostEqual(self.edit.length(), 60 + 1.6)
        self.edit.start_at(40)
        self.assertFalse(self.edit.slow_down(30), "that moment is not in the clip any more")


class TimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.edit = Edit(60.0, [Part(10, 20), Part(30, 40, speed=2.0), Part(50, 60, speed=0.5)])

    def test_output_time(self) -> None:
        self.assertAlmostEqual(self.edit.length(), 10 + 5 + 20)
        self.assertAlmostEqual(self.edit.to_output(15), 5)
        self.assertAlmostEqual(self.edit.to_output(36), 13)
        self.assertAlmostEqual(self.edit.to_output(55), 25)
        self.assertIsNone(self.edit.to_output(25))
        self.assertAlmostEqual(self.edit.shown_until(25), 10)
        self.assertAlmostEqual(self.edit.shown_until(5), 0)

    def test_playback_skips_what_was_removed(self) -> None:
        self.assertEqual(self.edit.next_kept(0), 10)
        self.assertEqual(self.edit.next_kept(12), 12)
        self.assertEqual(self.edit.next_kept(20), 30)
        self.assertIsNone(self.edit.next_kept(60))

    def test_a_text_across_a_cut_stays_in_one_piece(self) -> None:
        spans = self.edit.spans(18, 32)
        self.assertEqual([(round(a, 3), round(b, 3)) for a, b in spans], [(8, 11)])
        self.assertEqual(self.edit.spans(21, 29), [])

    def test_marks_move_along(self) -> None:
        self.assertEqual(self.edit.moved_marks([(12, "Kill"), (25, "Kill"), (30, "Ace")]), [(2, "Kill"), (10, "Ace")])


class RememberingTest(unittest.TestCase):
    def test_there_and_back(self) -> None:
        edit = Edit(
            30.0, [Part(1, 9, zoom=2.0, x=0.2), Part(12, 20, speed=0.5)], [Caption("Hello", 2, 5, style="box")],
            shape="9:16", fill=False, volumes=[1.0, 0.0], music=Music("/tmp/song.mp3", 0.5, 12.0), fade_out=0.5,
        )  # fmt: skip
        self.assertEqual(Edit.from_json(edit.to_json(), 30.0), edit)

    def test_nonsense_never_locks_a_clip(self) -> None:
        for text in ("", "null", "[]", "{", '{"parts": 3}', '{"parts": [{"start": "x", "end": 4}], "shape": "7:3"}',
                     '{"parts": [{"start": 5}], "captions": [{"text": "a"}], "volumes": ["loud"], "music": 4}',
                     '{"parts": [{"start": 90, "end": 99}], "fade_in": "NaN"}'):  # fmt: skip
            with self.subTest(text=text):
                edit = Edit.from_json(text, 30.0)
                self.assertEqual(_ranges(edit), [(0, 30)])
                self.assertGreater(edit.length(), 0)

    def test_a_shorter_file_limits_the_parts(self) -> None:
        stored = json.dumps({"parts": [{"start": 2, "end": 50, "speed": 99, "zoom": 0}]})
        part = Edit.from_json(stored, 30.0).parts[0]
        self.assertEqual((part.start, part.end, part.speed, part.zoom), (2, 30, 4.0, 1.0))


class PictureTest(unittest.TestCase):
    def test_sizes(self) -> None:
        size = editing.canvas_size
        self.assertEqual(size("", 1920, 1080), (1920, 1080))
        self.assertEqual(size("", 1920, 1080, 720), (1280, 720))
        self.assertEqual(size("", 1440, 2560, 1080), (1080, 1920))
        self.assertEqual(size("9:16", 1920, 1080), (1080, 1920))
        self.assertEqual(size("1:1", 2560, 1440, 1080), (1080, 1080))
        self.assertEqual(size("4:5", 1920, 1080), (1080, 1350))
        self.assertEqual(size("", 1280, 720, 1080), (1280, 720), "never larger than the clip")

    def test_filling_and_showing_everything(self) -> None:
        part = Part(0, 1)
        seen, shown = editing.view(1920, 1080, (1080, 1920), part, True)
        self.assertEqual([round(each) for each in seen], [656, 0, 608, 1080])
        self.assertEqual([round(each) for each in shown], [0, 0, 1080, 1920])
        seen, shown = editing.view(1920, 1080, (1080, 1920), part, False)
        self.assertEqual([round(each) for each in seen], [0, 0, 1920, 1080])
        self.assertEqual([round(each) for each in shown], [0, 656, 1080, 608])

    def test_the_view_never_leaves_the_picture(self) -> None:
        for x, y in ((0, 0), (1, 1), (0.5, 0.1)):
            seen, _shown = editing.view(1920, 1080, (1920, 1080), Part(0, 1, zoom=3, x=x, y=y), True)
            self.assertGreaterEqual(seen[0], 0)
            self.assertGreaterEqual(seen[1], 0)
            self.assertLessEqual(seen[0] + seen[2], 1920.001)
            self.assertLessEqual(seen[1] + seen[3], 1080.001)

    def test_a_small_file_gets_a_picture_that_fits(self) -> None:
        self.assertEqual(editing._step_down(9000, (1920, 1080), 60), (1080, 60))
        self.assertEqual(editing._step_down(3000, (1920, 1080), 60), (720, 60))
        self.assertEqual(editing._step_down(1400, (1920, 1080), 60), (720, 30))
        self.assertEqual(editing._step_down(200, (1920, 1080), 60), (360, 30))
        self.assertEqual(editing._step_down(3000, (640, 360), 60), (360, 60))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class ExportTest(unittest.TestCase):
    """Real files: a test picture with a 440 Hz tone as the game and 880 Hz as the microphone."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = Path(tempfile.mkdtemp(prefix="clipz-edit-test-"))
        cls.clip = cls.folder / "a clip's name, 100% odd.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=8", "-f", "lavfi", "-i",
             "sine=440:d=8:r=48000", "-f", "lavfi", "-i", "sine=880:d=8:r=48000", "-map", "0", "-map", "1", "-map", "2",
             "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", str(cls.clip)],
            check=True,
        )  # fmt: skip
        cls.song = cls.folder / "song.wav"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=220:d=20:r=48000", str(cls.song)], check=True
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.folder, ignore_errors=True)

    def make(self, edit: Edit, output: Output = Output(), **options: object) -> tuple[Path, object]:
        target = self.folder / f"{self.id().rsplit('.', 1)[-1]}{output.suffix()}"
        made = editing.export(self.clip, edit, target, output, **options)  # type: ignore[arg-type]
        self.assertEqual(made, target)
        self.assertEqual([each.name for each in self.folder.iterdir() if ".part" in each.name], [])
        return made, probe_media(made)

    def loudness(self, path: Path, frequency: int) -> float:
        """How loud one tone is, in decibels."""
        said = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(path), "-map", "0:a:0", "-af",
             f"bandpass=f={frequency}:width_type=h:w=40,volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, check=True,
        ).stderr  # fmt: skip
        return float(said.split("mean_volume:")[1].split("dB")[0])

    def test_parts_speed_and_one_sound_track(self) -> None:
        steps: list[float] = []
        edit = Edit(8.0, [Part(1, 2), Part(3, 5, speed=2.0), Part(6, 7, speed=0.25)])
        _path, info = self.make(edit, progress=steps.append)
        self.assertAlmostEqual(info.duration_sec, 1 + 1 + 4, delta=0.12)
        self.assertEqual((info.width, info.height, info.audio_tracks), (640, 360, 1))
        self.assertEqual(steps[-1], 1.0)
        self.assertEqual(steps, sorted(steps))

    def test_a_plain_trim_is_copied(self) -> None:
        _path, info = self.make(Edit(8.0, [Part(2, 6)]), Output(exact=False))
        self.assertEqual(info.audio_tracks, 2, "copied with both sound tracks")
        self.assertAlmostEqual(info.duration_sec, 4, delta=1.1)

    def test_shape_zoom_text_and_fades(self) -> None:
        asked = []

        def paint(caption: Caption, width: int, height: int, image: Path) -> tuple[int, int]:
            asked.append((caption.text, width, height))
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red@0.5:s=60x20,format=rgba", "-frames:v", "1", str(image)],
                check=True,
            )
            return 10, 12

        edit = Edit(8.0, [Part(0, 2, zoom=2.0, x=0.1), Part(4, 5)], [Caption("GG", 1, 4.5), Caption("  ", 0, 1)],
                    shape="9:16", fill=False, fade_in=0.5, fade_out=0.5)  # fmt: skip
        _path, info = self.make(edit, paint=paint)
        self.assertEqual((info.width, info.height), (360, 640))
        self.assertAlmostEqual(info.duration_sec, 3, delta=0.12)
        self.assertEqual(asked, [("GG", 360, 640)], "an empty text is not drawn")

    def test_sound_volumes_and_music(self) -> None:
        path, _info = self.make(Edit(8.0, [Part(0, 4)], volumes=[1.0, 0.0], music=Music(str(self.song), 1.0, 3.0)))
        self.assertGreater(self.loudness(path, 440), -40)
        self.assertLess(self.loudness(path, 880), -50, "the microphone is off")
        self.assertGreater(self.loudness(path, 220), -40)

    def test_no_sound_at_all(self) -> None:
        _path, info = self.make(Edit(8.0, [Part(0, 2)], volumes=[0.0, 0.0]))
        self.assertEqual(info.audio_tracks, 0)

    def test_only_the_sound(self) -> None:
        path, info = self.make(Edit(8.0, [Part(0, 2), Part(4, 6)]), Output(kind="mp3"))
        self.assertAlmostEqual(info.duration_sec, 4, delta=0.15)
        self.assertGreater(self.loudness(path, 880), -40)
        with self.assertRaisesRegex(RuntimeError, "no sound"):
            self.make(Edit(8.0, [Part(0, 2)], volumes=[0.0, 0.0]), Output(kind="mp3"))

    def test_a_gif(self) -> None:
        path, info = self.make(Edit(8.0, [Part(0, 1), Part(2, 3)]), Output(kind="gif", gif_width=240, gif_fps=10))
        self.assertEqual(path.read_bytes()[:4], b"GIF8")
        self.assertEqual((info.width, info.height), (240, 136))

    def test_a_size_limit_is_kept(self) -> None:
        path, info = self.make(Edit(8.0, volumes=[1.0, 1.0]), Output(max_mb=1))
        self.assertLessEqual(path.stat().st_size, 1_000_000)
        self.assertGreater(path.stat().st_size, 300_000, "the space should be used")
        self.assertAlmostEqual(info.duration_sec, 8, delta=0.12)

    def test_joining_clips_of_different_sizes(self) -> None:
        other = self.folder / "other.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=300x400:r=25:d=3", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(other)], check=True,
        )  # fmt: skip
        edit = editing.joined([(self.clip, 1, 3), (other, 0, 2)])
        _path, info = self.make(edit)
        self.assertEqual((info.width, info.height, info.audio_tracks), (640, 360, 1))
        self.assertAlmostEqual(info.duration_sec, 4, delta=0.12)

    def test_stopping_leaves_nothing_behind(self) -> None:
        stop = threading.Event()
        before = set(self.folder.iterdir())
        with self.assertRaises(editing.Cancelled):
            editing.export(self.clip, Edit(8.0, [Part(0, 8, speed=0.25)]), self.folder / "stopped.mp4",
                           progress=lambda _share: stop.set(), cancel=stop)  # fmt: skip
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_a_missing_file_is_named(self) -> None:
        with self.assertRaisesRegex(FileNotFoundError, "gone.mp4"):
            editing.export(self.folder / "gone.mp4", Edit(3.0, volumes=[0.5]), self.folder / "x.mp4")


if __name__ == "__main__":
    unittest.main()
