"""The player and editor page: dragging on the timeline, the keys, undoing, remembering edits and exporting them."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from clipz import catalog
from clipz.edit import Caption, Edit, Output, Part

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtTest import QTest

    from clipz.ui.desk import Desk
    from clipz.ui.timeline import Timeline, clock
except ImportError as exc:
    raise unittest.SkipTest(f"PyQt6 unavailable: {exc}") from exc

Qt = QtCore.Qt
LEFT = Qt.MouseButton.LeftButton
NONE = Qt.KeyboardModifier.NoModifier
SECONDS = 6.0


def application() -> QtWidgets.QApplication:
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert isinstance(app, QtWidgets.QApplication)
    return app


def wait_for(found: Callable[[], Any], seconds: float = 20.0) -> bool:
    """Let Qt work until `found` says yes."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if found():
            return True
        QTest.qWait(20)
    return bool(found())


class RemoveFileTest(unittest.TestCase):
    def test_windows_gets_a_moment_when_a_helper_still_reads_the_file(self) -> None:
        from clipz import tools

        busy = PermissionError(13, "in use")
        with mock.patch.object(tools.os, "name", "nt"), mock.patch.object(tools.time, "sleep"):
            file = mock.Mock()
            file.unlink.side_effect = [busy, busy, None]
            tools.remove_file(file)
            self.assertEqual(file.unlink.call_count, 3)
            file.unlink.side_effect = busy
            with self.assertRaises(PermissionError):
                tools.remove_file(file, patience=0)


class DeskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = application()
        self.desk = Desk()
        self.desk.open(Edit(SECONDS))
        self.heard = 0
        self.desk.changed.connect(self._hear)

    def _hear(self) -> None:
        self.heard += 1

    def test_every_change_can_be_undone_and_repeated(self) -> None:
        desk = self.desk
        self.assertFalse(desk.can_undo())
        self.assertTrue(desk.change(lambda edit: edit.split(2.0)))
        desk.at = 4.0
        self.assertTrue(desk.change(lambda edit: edit.remove(desk.part_index())))
        self.assertEqual([(part.start, part.end) for part in desk.edit.parts], [(0.0, 2.0)])
        desk.undo()
        self.assertEqual(len(desk.edit.parts), 2)
        desk.undo()
        self.assertTrue(desk.edit.untouched())
        self.assertFalse(desk.can_undo())
        desk.redo()
        desk.redo()
        self.assertEqual(desk.edit.length(), 2.0)
        self.assertFalse(desk.can_redo())

    def test_what_changes_nothing_is_no_step(self) -> None:
        self.assertFalse(self.desk.change(lambda edit: edit.remove(0)))  # the last part always stays
        self.assertFalse(self.desk.can_undo())
        self.assertEqual(self.heard, 0)

    def test_moving_a_slider_is_one_step(self) -> None:
        for volume in (0.9, 0.7, 0.4):
            self.desk.change(lambda edit, now=volume: edit.set_volume(0, now), together="game")
        self.desk.change(lambda edit: edit.set_volume(1, 0.0), together="voice")
        self.desk.undo()
        self.assertEqual(self.desk.edit.volume(1), 1.0)
        self.assertEqual(self.desk.edit.volume(0), 0.4)
        self.desk.undo()
        self.assertTrue(self.desk.edit.untouched())

    def test_dragging_is_one_step_and_can_not_be_undone_halfway(self) -> None:
        self.desk.grab()
        for at in (1.0, 1.5, 2.0):
            self.desk.edit.move_edge(0, "start", at)
        self.desk.undo()
        self.assertEqual(self.desk.edit.parts[0].start, 2.0)
        self.desk.drop()
        self.desk.undo()
        self.assertTrue(self.desk.edit.untouched())

    def test_the_real_length_replaces_the_one_from_the_library(self) -> None:
        self.desk.set_duration(6.4)
        self.assertEqual(self.desk.edit.parts[-1].end, 6.4)
        self.desk.change(lambda edit: edit.end_at(5.0))
        self.desk.set_duration(7.0)
        self.assertEqual(self.desk.edit.parts[-1].end, 5.0)  # what was cut off stays cut off

    def test_the_smallest_part_survives_being_stored(self) -> None:
        edit = Edit(SECONDS)
        edit.move_edge(0, "end", 0.0)
        again = Edit.from_json(edit.to_json(), SECONDS)
        self.assertEqual(again.parts, edit.parts)


class TimelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = application()
        self.moments = catalog.moments(
            {"marks": json.dumps([[2.0, "Kill"], [3.0, "Kill"], [3.05, "DoubleKill"], [4.0, "BombDefuse"]]), "duration_sec": SECONDS}
        )
        self.edit = Edit(SECONDS)
        self.line = Timeline()
        self.line.load(self.edit, self.moments)
        self.line.resize(1228, self.line.height())  # 200 pixels for each second
        self.line.show()
        self.sought: list[float] = []
        self.line.seek_requested.connect(self.sought.append)

    def tearDown(self) -> None:
        self.line.close()

    def spot(self, seconds: float, y: float = 80.0) -> QtCore.QPoint:
        return QtCore.QPointF(self.line._x(seconds), y).toPoint()

    def drag(self, start: QtCore.QPoint, end: QtCore.QPoint) -> None:
        QTest.mousePress(self.line, LEFT, NONE, start)
        for step in range(1, 6):
            QTest.mouseMove(self.line, start + (end - start) * step / 5)
        QTest.mouseRelease(self.line, LEFT, NONE, end)

    def test_kills_are_counted_and_a_double_kill_is_no_third_one(self) -> None:
        self.assertEqual([(moment.count, moment.label) for moment in self.moments], [(1, "Kill"), (2, "DoubleKill"), (0, "BombDefuse")])
        alone = catalog.moments({"marks": json.dumps([[2.0, "TripleKill"]]), "duration_sec": SECONDS})
        self.assertEqual((alone[0].count, alone[0].tier), (3, "bronze"))

    def test_a_click_jumps_there(self) -> None:
        QTest.mouseClick(self.line, LEFT, NONE, self.spot(1.5))
        self.assertAlmostEqual(self.sought[-1], 1.5, delta=0.02)

    def test_a_click_on_a_medal_starts_shortly_before_it(self) -> None:
        QTest.mouseClick(self.line, LEFT, NONE, self.spot(3.0, 34.0))
        self.assertAlmostEqual(self.sought[-1], 2.05, delta=0.06)

    def test_dragging_the_ends_cuts_and_shows_the_last_picture_that_stays(self) -> None:
        self.drag(self.spot(0.0) + QtCore.QPoint(3, 0), self.spot(1.0))
        self.assertAlmostEqual(self.edit.parts[0].start, 1.0, delta=0.03)
        self.drag(self.spot(6.0) - QtCore.QPoint(3, 0), self.spot(5.0))
        self.assertAlmostEqual(self.edit.parts[0].end, 5.0, delta=0.03)
        self.assertLess(self.sought[-1], self.edit.parts[0].end)

    def test_an_edge_snaps_to_a_play(self) -> None:
        self.drag(self.spot(0.0) + QtCore.QPoint(3, 0), self.spot(2.0) + QtCore.QPoint(5, 0))
        self.assertEqual(self.edit.parts[0].start, 2.0)

    def test_a_double_click_brings_back_what_was_left_out(self) -> None:
        wanted: list[float] = []
        self.line.restore_requested.connect(wanted.append)
        self.edit.start_at(2.5)
        self.line.set_edit(self.edit)
        QTest.mouseDClick(self.line, LEFT, NONE, self.spot(1.0))
        self.assertAlmostEqual(wanted[0], 1.0, delta=0.02)

    def test_a_text_can_be_moved_and_made_longer(self) -> None:
        self.edit.captions.append(Caption("hello", 1.0, 2.0))
        self.line.set_edit(self.edit)
        lane = self.line.height() - 18.0
        self.drag(self.spot(1.5, lane), self.spot(2.6, lane))
        text = self.edit.captions[0]
        self.assertAlmostEqual(text.start, 2.1, delta=0.05)
        self.assertAlmostEqual(text.end - text.start, 1.0)
        self.drag(self.spot(text.end, lane), self.spot(5.0, lane))
        self.assertAlmostEqual(text.end, 5.0, delta=0.05)

    def test_zooming_keeps_the_moment_under_the_pointer(self) -> None:
        before = self.line._x(4.0)
        self.line.zoom(3.0, 4.0)
        self.assertTrue(self.line.is_zoomed())
        self.assertAlmostEqual(self.line._x(4.0), before, delta=0.5)
        for _ in range(30):
            self.line.zoom(2.0)
        self.assertFalse(self.line.can_zoom_in())
        self.line.zoom(0.0001)
        self.assertFalse(self.line.is_zoomed())

    def test_it_draws_every_state(self) -> None:
        self.edit.parts = [Part(0.0, 1.0), Part(1.0, 2.0, speed=0.5, zoom=2.0), Part(4.0, 5.0)]
        self.edit.captions = [Caption("", 0.0, 1.0), Caption("text", 1.0, 5.0)]
        self.line.set_waves([[0.5] * 300, [0.2] * 300])
        film = QtGui.QPixmap(4240, 60)
        film.fill(Qt.GlobalColor.darkGreen)
        self.line.set_film(film)
        self.line.set_edit(self.edit)
        self.line.choose_caption(1)
        self.assertFalse(self.line.grab().isNull())

    def test_clock(self) -> None:
        self.assertEqual(clock(67.34), "1:07.3")


def sample(path: Path) -> Path:
    """Six seconds of a moving picture, with the game on one sound track and a voice on the other."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={SECONDS}",
         "-f", "lavfi", "-i", f"sine=440:duration={SECONDS}", "-f", "lavfi", "-i", f"sine=880:duration={SECONDS}",
         "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p",
         "-c:a", "aac", str(path)],
        check=True, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    return path


class EditorInTheAppTest(unittest.TestCase):
    """The page inside the real window, with real files, but with folders of its own."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="clipz_editor_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        own = {f"XDG_{name}": str(root / name.lower()) for name in ("CONFIG_HOME", "DATA_HOME", "CACHE_HOME", "RUNTIME_DIR")}
        environment = mock.patch.dict(os.environ, own)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CLIPZ_CONFIG", "CACHYCLIP_CONFIG", "DBUS_SESSION_BUS_ADDRESS"):
            os.environ.pop(name, None)

        from clipz.config import load_config, save_config
        from clipz.db import ClipDatabase
        from clipz.gui import _apply_palette
        from clipz.theme import build_stylesheet
        from clipz.ui.assets import ensure_assets
        from clipz.ui.window import ClipzWindow

        cfg = load_config()
        cfg["general"].update(autostart_replay=False, clips_dir=str(root / "clips"))
        cfg["autoclip"]["auto_install_game_configs"] = False
        cfg["shortcuts"]["global_enabled"] = False
        save_config(cfg)
        self.db = ClipDatabase()
        now = time.time()
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(now))
        self.files = []
        for number, trigger in enumerate(("Manual", "DoubleKill")):
            path = sample(root / f"Counter-Strike-2_{trigger}_{stamp}.mp4")
            self.db.add_clip(
                path, "Counter-Strike 2", trigger, duration_sec=SECONDS, size_bytes=path.stat().st_size, width=640, height=360, fps=30.0,
                audio_tracks=2, created_at=now - 60 + number, marks=[(2.0, "Kill"), (4.0, "DoubleKill")] if number else [],
            )  # fmt: skip
            self.files.append(path)
        self.app = application()
        self.app.setStyle("Fusion")
        _apply_palette(self.app, QtGui)
        self.app.setStyleSheet(build_stylesheet(ensure_assets()))
        QtCore.QStandardPaths.setTestModeEnabled(True)
        self.window = ClipzWindow(QtGui.QIcon())
        self.addCleanup(self._quit)
        self.window.show()
        self.window.activateWindow()
        QTest.qWait(50)
        self.page = self.window.editor_page
        self.clip = self.db.list_clips(limit=1)[0]
        self.window._open_in_editor(self.clip, autoplay=False)
        self.assertTrue(wait_for(lambda: self.page.playback._frame_at is not None), "no picture arrived")
        QTest.qWait(30)

    def _quit(self) -> None:
        with mock.patch.object(QtWidgets.QApplication, "quit"):
            self.window._quit_app()
        self.window.deleteLater()
        QTest.qWait(20)

    def key(self, key: Qt.Key, modifiers: Qt.KeyboardModifier = NONE) -> None:
        QTest.keyClick(self.page, key, modifiers)
        QTest.qWait(10)

    def seek(self, seconds: float) -> None:
        self.page.playback.seek(seconds)
        self.assertTrue(wait_for(lambda: self.page.playback._waiting is None and abs(self.page.playback.shown_frame() - seconds) < 0.05))

    def test_cutting_with_the_keys_and_finding_it_again_later(self) -> None:
        page, desk = self.page, self.page.desk
        self.seek(1.0)
        self.key(Qt.Key.Key_I)
        self.assertAlmostEqual(desk.edit.parts[0].start, 1.0, delta=0.04)
        self.seek(3.0)
        self.key(Qt.Key.Key_S)
        self.assertEqual(len(desk.edit.parts), 2)
        self.key(Qt.Key.Key_Delete)  # the part that begins at the playhead
        self.assertAlmostEqual(desk.edit.length(), 2.0, delta=0.08)
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(desk.edit.parts), 2)
        self.key(Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(desk.edit.parts), 1)

        kept = desk.edit.to_json()
        other = self.db.list_clips(limit=2)[1]
        self.window._open_in_editor(other, autoplay=False)
        self.assertTrue(desk.edit.untouched())
        self.assertFalse(desk.can_undo())
        self.assertEqual(self.db.get_clip(int(self.clip["id"]))["edit"], kept)
        self.window._open_in_editor(self.clip, autoplay=False)
        self.assertEqual(desk.edit.to_json(), kept)
        self.assertEqual(page.time_label.text(), "0:00 / 0:02")

    def test_letters_go_into_the_text_and_not_to_the_tools(self) -> None:
        page = self.page
        self.key(Qt.Key.Key_T)
        self.assertEqual(page.tool(), "text")
        self.assertTrue(page.text_panel.words.hasFocus())
        QTest.keyClicks(page.text_panel.words, "silo, ok")
        edit = page.desk.edit
        self.assertEqual(edit.captions[0].text, "silo, ok")
        self.assertEqual(len(edit.parts), 1)
        self.assertEqual(edit.gaps(), [])
        self.assertIs(page.screen.currentWidget(), page.canvas)  # only the canvas can show a text
        page.desk.undo()
        self.assertEqual(page.desk.edit.captions[0].text, "")

    def test_the_plain_video_is_shown_while_the_picture_is_as_recorded(self) -> None:
        page = self.page
        self.assertIs(page.screen.currentWidget(), page.video)
        page.desk.change(lambda edit: setattr(edit, "shape", "9:16"))
        self.assertIs(page.screen.currentWidget(), page.canvas)
        page.desk.undo()
        self.assertIs(page.screen.currentWidget(), page.video)

    def test_playing_leaves_out_what_was_cut(self) -> None:
        page = self.page
        page.desk.change(lambda edit: setattr(edit, "parts", [Part(1.0, 1.4), Part(4.0, 4.4)]))
        seen: list[float] = []
        page.playback.moved.connect(seen.append)
        page.playback.seek(1.0)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(wait_for(page.playback.has_ended))
        self.assertFalse(page.is_playing())
        self.assertTrue(any(at > 4.1 for at in seen))
        self.assertFalse([at for at in seen if 1.5 < at < 3.95])

    def test_refreshing_the_library_does_not_disturb_the_page(self) -> None:
        self.page.open_tool("cut")
        self.page.desk.change(lambda edit: edit.split(3.0))
        self.window._reload_library()
        self.assertEqual(len(self.page.desk.edit.parts), 2)
        self.assertTrue(self.page.desk.can_undo())
        self.assertEqual(self.page.tool(), "cut")

    def test_export_makes_a_new_clip_and_leaves_the_recording_alone(self) -> None:
        page, before = self.page, self.files[1].read_bytes()
        page.desk.change(lambda edit: edit.start_at(1.5))
        page.desk.change(lambda edit: edit.set_volume(1, 0.0))
        page.open_tool("export")
        page.export_panel.start()
        self.assertIsNotNone(self.window._export_job)
        self.assertTrue(wait_for(lambda: self.window._export_job is None, 60))
        clips = self.db.list_clips(limit=9)
        self.assertEqual(len(clips), 3)
        made = clips[0]
        self.assertEqual(made["trigger_type"], "Edited")
        self.assertEqual(catalog.title_of(made), "Double kill")
        self.assertAlmostEqual(float(made["duration_sec"]), 4.5, delta=0.15)
        self.assertEqual([label for _at, label in catalog.marks(made)], ["Kill", "DoubleKill"])
        self.assertAlmostEqual(catalog.marks(made)[0][0], 0.5, delta=0.05)
        self.assertEqual(self.files[1].read_bytes(), before)
        self.assertTrue(page.export_panel.result.isVisibleTo(page.export_panel))
        self.assertIn("_edited", page.export_panel.result_name.text())

    def test_other_formats_and_names(self) -> None:
        window, page = self.window, self.page
        for output, ending in ((Output(kind="mp3"), ".mp3"), (Output(kind="gif", gif_width=320, gif_fps=10), ".gif")):
            window._export(Edit(SECONDS, [Part(0.0, 1.0)]), output)
            self.assertTrue(wait_for(lambda: window._export_job is None, 60))
            made = Path(page.export_panel._result)
            self.assertEqual(made.suffix, ending)
            self.assertGreater(made.stat().st_size, 1000)
        self.assertEqual(len(self.db.list_clips(limit=9)), 2)  # only videos belong into the library

    def test_an_export_can_be_stopped(self) -> None:
        window, folder = self.window, self.files[1].parent
        there = sorted(folder.glob("*"))
        window._export(Edit(SECONDS, [Part(0.0, SECONDS, speed=0.25)], shape="1:1", fill=False), Output(max_mb=50))
        window._stop_export()
        self.assertTrue(wait_for(lambda: window._export_job is None, 30))
        self.assertEqual(sorted(folder.glob("*")), there)
        self.assertTrue(self.page.export_panel.go.isVisibleTo(self.page.export_panel))

    def test_the_picture_on_the_screen_can_be_saved(self) -> None:
        page = self.page
        self.seek(2.0)
        page._save_picture()
        self.assertTrue(wait_for(lambda: page.export_panel._result.endswith(".png")))
        self.assertEqual(QtGui.QImage(page.export_panel._result).size(), QtCore.QSize(640, 360))
        page.export_panel.set_result("")
        page.desk.change(lambda edit: setattr(edit, "shape", "1:1"))
        page._save_picture()
        self.assertEqual(QtGui.QImage(page.export_panel._result).size(), QtCore.QSize(360, 360))

    def test_a_missing_file_is_explained(self) -> None:
        from clipz.tools import remove_file

        self.page.release_file()
        remove_file(self.files[0], patience=20)  # on Windows, whoever makes the preview pictures may still be reading it
        self.window._open_in_editor(self.db.list_clips(limit=2)[1], autoplay=True)
        self.assertIs(self.page.screen.currentWidget(), self.page.notice)
        self.assertIn("no longer on the disk", self.page.notice.text())
        self.assertFalse(self.page.is_playing())

    def test_every_tool_opens_and_a_second_click_closes_it(self) -> None:
        page = self.page
        for name, _glyph, _label in page.rail.TOOLS:
            page._on_tool(name) if page.tool() != name else None
            self.assertEqual(page.tool(), name)
            self.assertFalse(page.grab().isNull())
        page._on_tool("details")
        self.assertEqual(page.tool(), "")
        self.assertFalse(page.panel_side.isVisible())


if __name__ == "__main__":
    unittest.main()
