"""Showing Clipz a play: the box has to be exact, and no picture may stay behind that nobody uses."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from clipz.games_live import Cue

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtMultimedia import QVideoFrame
    from PyQt6.QtTest import QTest

    from clipz.ui.teach_dialog import Box, Stage, TeachDialog
except ImportError as exc:
    raise unittest.SkipTest(f"PyQt6 unavailable: {exc}") from exc

Qt = QtCore.Qt
LEFT, RIGHT = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton
NONE, SHIFT, CONTROL = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier
RATE = 30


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
        QTest.qWait(10)
    return bool(found())


def spot(stage: Stage, x: int, y: int) -> QtCore.QPoint:
    """Where the corner of a pixel of the clip is on the stage."""
    return stage.on_screen(Box(x, y, x + 1, y + 1)).topLeft()


def drag(stage: Stage, start: QtCore.QPoint, end: QtCore.QPoint, button: Qt.MouseButton = LEFT, *, drop: bool = True) -> None:
    QTest.mousePress(stage, button, NONE, start)
    QTest.mouseMove(stage, (start + end) / 2)
    QTest.mouseMove(stage, end)
    if drop:
        QTest.mouseRelease(stage, button, NONE, end)


def wheel(stage: Stage, at: QtCore.QPoint, notches: int) -> None:
    for _ in range(abs(notches)):
        turn = QtCore.QPoint(0, 120 if notches > 0 else -120)
        place, nowhere, phase = QtCore.QPointF(at), QtCore.QPoint(), Qt.ScrollPhase.NoScrollPhase
        event = QtGui.QWheelEvent(place, stage.mapToGlobal(place), nowhere, turn, Qt.MouseButton.NoButton, NONE, phase, False)
        QtWidgets.QApplication.sendEvent(stage, event)


def closer(stage: Stage, x: int, y: int) -> None:
    """Zoom in as far as it goes, until a pixel of the clip is larger than one of the screen."""
    wheel(stage, spot(stage, x, y), 14)


class StageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = application()
        self.image = QtGui.QImage(1920, 1080, QtGui.QImage.Format.Format_RGB32)
        self.image.fill(QtGui.QColor(90, 90, 90))
        painter = QtGui.QPainter(self.image)
        painter.fillRect(1500, 80, 40, 20, QtGui.QColor(255, 255, 255))  # the kill icon
        painter.end()
        self.stage = Stage()
        self.addCleanup(self.stage.deleteLater)
        self.stage.resize(800, 500)
        self.stage.set_frame(QVideoFrame(self.image))
        self.stage.show()
        self.stage.picture()
        self.heard = 0
        self.stage.box_changed.connect(self._hear)

    def _hear(self) -> None:
        self.heard += 1

    def test_the_picture_is_fitted(self) -> None:
        self.assertEqual(self.stage.frame_rect(), QtCore.QRectF(0, 25, 800, 450))

    def test_a_box_can_be_drawn_in_any_direction(self) -> None:
        for start, end in (((600, 300), (900, 500)), ((900, 500), (600, 300)), ((600, 500), (900, 300))):
            self.stage.set_box(None)
            drag(self.stage, spot(self.stage, *start), spot(self.stage, *end))
            for edge, wanted in zip(self.stage.box() or (0, 0, 0, 0), (600, 300, 900, 500)):
                self.assertAlmostEqual(edge, wanted, delta=3)  # a pixel of this small stage is 2.4 pixels of the clip

    def test_a_box_ends_at_the_edge_of_the_picture(self) -> None:
        drag(self.stage, QtCore.QPoint(700, 440), QtCore.QPoint(2000, 499))
        box = self.stage.box()
        assert box is not None
        self.assertEqual((box.right, box.bottom), (1920, 1080))
        drag(self.stage, QtCore.QPoint(5, 5), QtCore.QPoint(200, 200))  # it may also begin in the black beside the picture
        box = self.stage.box()
        assert box is not None
        self.assertEqual(box.top, 0)

    def test_zoomed_in_the_box_is_exact(self) -> None:
        closer(self.stage, 1520, 90)
        drag(self.stage, spot(self.stage, 1500, 80), spot(self.stage, 1540, 100))
        self.assertEqual(self.stage.box(), Box(1500, 80, 1540, 100))
        area = self.stage.area()
        assert area is not None
        for share, wanted in zip(area, (1500 / 1920, 80 / 1080, 40 / 1920, 20 / 1080)):
            self.assertAlmostEqual(share, wanted)
        icon = self.stage.cut_out()
        self.assertEqual((icon.width(), icon.height()), (40, 20))
        darkest = min(icon.pixelColor(x, y).lightness() for x in range(40) for y in range(20))
        self.assertGreater(darkest, 240)  # the icon and nothing around it

    def test_a_click_or_a_shaky_hand_leaves_the_box_alone(self) -> None:
        self.stage.set_box(Box(600, 300, 900, 500))
        self.heard = 0
        for at in (QtCore.QPoint(20, 440), QtCore.QPoint(300, 190)):
            QTest.mouseClick(self.stage, LEFT, NONE, at)
        drag(self.stage, QtCore.QPoint(20, 440), QtCore.QPoint(22, 441))
        self.assertEqual((self.stage.box(), self.heard), (Box(600, 300, 900, 500), 0))

    def test_every_grip_moves_its_own_edges(self) -> None:
        closer(self.stage, 1500, 90)
        before = Box(1480, 75, 1530, 110)
        grips = {
            "top left": (1480, 75), "top": (1505, 75), "top right": (1530, 75), "right": (1530, 92),
            "bottom right": (1530, 110), "bottom": (1505, 110), "bottom left": (1480, 110), "left": (1480, 92),
        }  # fmt: skip
        for name, (x, y) in grips.items():
            for dx, dy in ((7, 5), (-6, -4)):
                with self.subTest(name, dx=dx, dy=dy):
                    self.stage.set_box(before)
                    drag(self.stage, spot(self.stage, x, y), spot(self.stage, x + dx, y + dy))
                    wanted = before._replace(
                        left=before.left + dx * ("left" in name), right=before.right + dx * ("right" in name),
                        top=before.top + dy * ("top" in name), bottom=before.bottom + dy * ("bottom" in name),
                    )  # fmt: skip
                    self.assertEqual(self.stage.box(), wanted)

    def test_a_grip_can_be_dragged_past_the_other_side(self) -> None:
        closer(self.stage, 1500, 90)
        self.stage.set_box(Box(1480, 75, 1530, 110))
        drag(self.stage, spot(self.stage, 1480, 92), spot(self.stage, 1550, 92))
        self.assertEqual(self.stage.box(), Box(1530, 75, 1550, 110))

    def test_the_box_moves_as_a_whole_and_stays_in_the_picture(self) -> None:
        self.stage.set_box(Box(1400, 100, 1700, 300))
        drag(self.stage, spot(self.stage, 1550, 200), QtCore.QPoint(2000, -300))
        self.assertEqual(self.stage.box(), Box(1620, 0, 1920, 200))

    def test_the_arrow_keys_move_it_by_one_pixel_of_the_clip(self) -> None:
        self.stage.set_box(Box(600, 300, 900, 500))
        for key in (Qt.Key.Key_Right, Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_Up):
            QTest.keyClick(self.stage, key)
        self.assertEqual(self.stage.box(), Box(601, 299, 901, 499))
        QTest.keyClick(self.stage, Qt.Key.Key_Left, CONTROL)
        self.assertEqual(self.stage.box(), Box(591, 299, 891, 499))

    def test_with_shift_they_change_its_size(self) -> None:
        self.stage.set_box(Box(600, 300, 606, 500))
        QTest.keyClick(self.stage, Qt.Key.Key_Right, SHIFT)
        QTest.keyClick(self.stage, Qt.Key.Key_Up, SHIFT)
        self.assertEqual(self.stage.box(), Box(600, 300, 607, 499))
        for _ in range(9):
            QTest.keyClick(self.stage, Qt.Key.Key_Left, SHIFT)
        self.assertEqual(self.stage.box(), Box(600, 300, 604, 499))  # it never disappears

    def test_a_box_needs_no_mouse(self) -> None:
        QTest.keyClick(self.stage, Qt.Key.Key_Down)
        box = self.stage.box()
        assert box is not None
        self.assertEqual(((box.left + box.right) // 2, (box.top + box.bottom) // 2), (960, 540))

    def test_the_view_follows_a_box_that_leaves_it(self) -> None:
        self.stage.set_box(Box(1500, 80, 1540, 100))
        closer(self.stage, 200, 900)
        self.assertFalse(self.stage.rect().intersects(self.stage.on_screen(Box(1500, 80, 1540, 100))))
        QTest.keyClick(self.stage, Qt.Key.Key_Right)
        self.assertTrue(self.stage.rect().contains(self.stage.on_screen(Box(1501, 80, 1541, 100))))

    def test_the_wheel_zooms_around_the_pointer(self) -> None:
        pointer = spot(self.stage, 1520, 90)
        for notches in (1, 3, 20, -2, -6):
            wheel(self.stage, pointer, notches)
            under = self.stage.pixel(QtCore.QPointF(pointer))
            self.assertAlmostEqual(under.x(), 1520, delta=3)
            self.assertAlmostEqual(under.y(), 90, delta=3)
            if notches == 20:
                self.assertEqual(self.stage.frame_rect().width(), 8 * 800)  # not closer than this
        wheel(self.stage, QtCore.QPoint(10, 490), -30)
        self.assertEqual(self.stage.frame_rect(), QtCore.QRectF(0, 25, 800, 450))

    def test_dragging_with_the_right_button_moves_the_view(self) -> None:
        drag(self.stage, QtCore.QPoint(400, 250), QtCore.QPoint(300, 250), RIGHT)
        self.assertEqual(self.stage.frame_rect().x(), 0)  # everything is visible already
        closer(self.stage, 960, 540)
        start, end = QtCore.QPoint(400, 250), QtCore.QPoint(280, 310)
        before = self.stage.pixel(QtCore.QPointF(start))
        drag(self.stage, start, end, RIGHT)
        after = self.stage.pixel(QtCore.QPointF(end))
        self.assertAlmostEqual(before.x(), after.x(), delta=0.5)
        self.assertAlmostEqual(before.y(), after.y(), delta=0.5)
        for _ in range(9):
            drag(self.stage, QtCore.QPoint(10, 10), QtCore.QPoint(790, 490), RIGHT)
        self.assertEqual(self.stage.frame_rect().topLeft(), QtCore.QPointF(0, 25))  # and no further
        self.assertIsNone(self.stage.box())

    def test_escape_takes_back_what_is_being_drawn(self) -> None:
        for before in (None, Box(600, 300, 900, 500)):
            self.stage.set_box(before)
            drag(self.stage, QtCore.QPoint(30, 60), QtCore.QPoint(90, 160), drop=False)
            self.assertTrue(self.stage.is_changing())
            QTest.keyClick(self.stage, Qt.Key.Key_Escape)
            QTest.mouseMove(self.stage, QtCore.QPoint(200, 200))
            QTest.mouseRelease(self.stage, LEFT, NONE, QtCore.QPoint(200, 200))
            self.assertEqual(self.stage.box(), before)

    def test_in_a_clip_of_another_size_the_box_stays_in_its_place(self) -> None:
        self.stage.set_box(Box(1500, 90, 1800, 120))
        self.stage.set_frame(QVideoFrame(self.image.scaled(1280, 720)))
        self.stage.picture()
        self.assertEqual(self.stage.box(), Box(1000, 60, 1200, 80))

    def test_only_what_is_around_the_box_gets_darker(self) -> None:
        self.stage.set_box(Box(600, 300, 900, 500))
        box, seen = self.stage.on_screen(Box(600, 300, 900, 500)), self.stage.grab().toImage()
        lightness = {(x, y): seen.pixelColor(x, y).lightness() for x in range(box.left() - 2, 700) for y in (box.center().y() + 20, 400)}
        middle = box.center().y() + 20
        self.assertAlmostEqual(lightness[box.left(), middle], 90, delta=3)  # the first pixel of the box itself
        self.assertEqual(lightness[box.left() - 2, middle], 255)  # the line around it
        self.assertLess(lightness[600, 400], 70)


class Recogniser:
    """Stands in for clipz.games_live.screen, which would really look for the picture."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.finds: list[float] = []
        self.refusal: Exception | None = None  # what make_cue() says
        self.problem: Exception | None = None  # what test_cue() says
        self.go_on = threading.Event()  # until then test_cue() is busy
        self.go_on.set()
        self.made: list[tuple[Path, float, tuple[float, ...], str]] = []
        self.tried: list[tuple[Cue, Path]] = []
        self.stopped = 0

    def cues_folder(self) -> Path:
        return self.folder

    def make_cue(self, clip: Path, seconds: float, area: tuple[float, float, float, float], name: str) -> Cue:
        if self.refusal is not None:
            raise self.refusal
        self.made.append((clip, seconds, area, name))
        picture = self.folder / f"new-{len(self.made)}.png"
        picture.write_bytes(b"a picture")
        return Cue(name, picture.name, area)

    def test_cue(self, cue: Cue, clip: Path, progress: Callable[[float], None], stopped: Callable[[], bool]) -> list[float]:
        if not (self.folder / cue.image).is_file():
            raise ValueError("Its picture is gone.")
        self.tried.append((cue, clip))
        progress(0.4)
        while not self.go_on.wait(0.01):
            if stopped():
                self.stopped += 1
                return self.finds[:1]
        if self.problem is not None:
            raise self.problem
        return self.finds

    def forget_cue(self, cue: Cue) -> None:
        (self.folder / cue.image).unlink()

    def pictures(self) -> list[str]:
        return sorted(picture.name for picture in self.folder.iterdir())


class TeachTest(unittest.TestCase):
    videos: tempfile.TemporaryDirectory[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.videos = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # Windows keeps files that were just open
        cls.addClassCleanup(cls.videos.cleanup)
        for name, picture in (("one", "testsrc2=size=640x360"), ("two", "smptebars=size=640x360")):
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"{picture}:rate={RATE}:duration=4", "-c:v", "libx264",
                 "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(Path(cls.videos.name, f"{name}.mp4"))],
                check=True, timeout=60, stdin=subprocess.DEVNULL,
            )  # fmt: skip

    def setUp(self) -> None:
        self.app = application()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        own = {f"XDG_{name}": str(root / name.lower()) for name in ("CONFIG_HOME", "DATA_HOME", "CACHE_HOME", "RUNTIME_DIR")}
        environment = mock.patch.dict(os.environ, own)
        environment.start()
        self.addCleanup(environment.stop)
        (root / "cues").mkdir()
        self.screen = Recogniser(root / "cues")
        stand_in = mock.patch("clipz.games_live.screen", self.screen, create=True)
        stand_in.start()
        self.addCleanup(stand_in.stop)
        self.one, self.two = (Path(self.videos.name, f"{name}.mp4") for name in ("one", "two"))

    def open(self, cue: Cue | None = None, files: tuple[Path, ...] = ()) -> TeachDialog:
        clips = [
            {"id": number, "filepath": str(path), "fps": RATE, "duration_sec": 4.0, "title": path.stem, "created_at": 1.7e9}
            for number, path in enumerate(files or (self.one, self.two), 1)
        ]
        dialog = TeachDialog("Fallen Aces", clips, cue=cue)
        self.addCleanup(self._close, dialog)
        dialog.resize(1080, 700)
        dialog.show()
        if Path(clips[0]["filepath"]).is_file():
            self.assertTrue(wait_for(lambda: not dialog.stage.picture().isNull()), "no picture")
        return dialog

    def _close(self, dialog: TeachDialog) -> None:
        self.screen.go_on.set()
        dialog.reject()
        dialog.deleteLater()
        self.app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def existing(self, **more: Any) -> Cue:
        picture = QtGui.QImage(60, 20, QtGui.QImage.Format.Format_RGB32)
        picture.fill(QtGui.QColor("#4080c0"))
        self.assertTrue(picture.save(str(self.screen.folder / "old.png")))
        return Cue("Headshot", "old.png", (0.7, 0.1, 0.1, 0.05), 0.8, **more)

    def draw(self, dialog: TeachDialog, box: tuple[int, int, int, int] = (400, 40, 520, 70)) -> None:
        """At twice the size, where the mouse hits every pixel."""
        dialog.stage.zoom(2.0, QtCore.QPointF(spot(dialog.stage, 460, 55)))
        drag(dialog.stage, spot(dialog.stage, *box[:2]), spot(dialog.stage, *box[2:]))
        self.assertEqual(dialog.stage.box(), Box(*box))

    def attempt(self, dialog: TeachDialog) -> None:
        QTest.mouseClick(dialog.try_button, LEFT)
        self.assertTrue(wait_for(lambda: dialog.try_button.isVisible() and not dialog._searches), "still trying")

    def said(self, dialog: TeachDialog) -> str:
        """The answer as it can be read."""
        if not dialog.answer.isVisible():
            return ""
        if dialog.words.isVisible():
            return dialog.words.text()
        return " ".join("".join(piece.text() for piece in word) for word in dialog.finds._words)

    # -------------------------------------------------------------- saving

    def test_saving_hands_over_the_box_the_moment_and_the_name(self) -> None:
        dialog = self.open()
        dialog.playback.seek(2.0)
        self.assertTrue(wait_for(lambda: abs(dialog._begins - 2.0) < 0.001))
        self.draw(dialog)
        self.assertEqual((dialog.cut_out.image().width(), dialog.cut_out.image().height()), (120, 30))
        QTest.keyClicks(dialog.name, " Victory ")
        dialog.strictness.setValue(70)
        QTest.mouseClick(dialog.save, LEFT)
        self.assertTrue(wait_for(lambda: not dialog.isVisible()))
        self.assertEqual(dialog.result(), QtWidgets.QDialog.DialogCode.Accepted)
        ((clip, seconds, area, _name),) = self.screen.made
        self.assertEqual(clip, self.one)
        self.assertEqual(area, (400 / 640, 40 / 360, 120 / 640, 30 / 360))
        self.assertTrue(2.0 - 1 / RATE < seconds < 2.0)  # the first picture from there on is the one that was visible
        self.assertEqual(dialog.cue, Cue("Victory", "new-1.png", area, 0.7))
        self.assertEqual(self.screen.pictures(), ["new-1.png"])

    def test_the_cut_out_is_the_picture_that_was_visible(self) -> None:
        dialog = self.open()
        dialog.playback.seek(1.5)
        self.assertTrue(wait_for(lambda: abs(dialog._begins - 1.5) < 0.001))
        self.draw(dialog)
        mine = dialog.cut_out.image().copy()
        self.assertEqual(mine, dialog.stage.picture().copy(400, 40, 120, 30))
        dialog.playback.seek(3.0)  # looking at something else changes nothing
        self.assertTrue(wait_for(lambda: abs(dialog._begins - 3.0) < 0.001))
        self.assertEqual(dialog.cut_out.image(), mine)
        assert dialog._take is not None
        self.assertLess(dialog._take.seconds, 1.5)

    def test_save_needs_a_box_and_a_name(self) -> None:
        dialog = self.open()
        self.assertFalse(dialog.save.isEnabled())
        self.assertFalse(dialog.try_button.isEnabled())
        self.draw(dialog)
        self.assertFalse(dialog.save.isEnabled())
        self.assertTrue(dialog.try_button.isEnabled())
        self.assertEqual(dialog.missing.text(), "It needs a name")
        dialog.name.setText("   ")
        self.assertFalse(dialog.save.isEnabled())
        dialog.name.setText("Kill")
        self.assertTrue(dialog.save.isEnabled())
        self.assertEqual(dialog.missing.text(), "")

    def test_a_first_box_that_is_taken_back_leaves_nothing_behind(self) -> None:
        dialog = self.open()
        dialog.name.setText("Kill")
        drag(dialog.stage, QtCore.QPoint(200, 300), QtCore.QPoint(300, 400), drop=False)
        self.assertTrue(dialog.save.isEnabled())
        QTest.keyClick(dialog.stage, Qt.Key.Key_Escape)
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.save.isEnabled())
        self.assertTrue(dialog.cut_out.image().isNull())

    # -------------------------------------------------------------- trying

    def test_trying_tells_where_it_was_found_and_jumps_there(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.screen.finds = [0.25, 1.5, 3.0]
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "Found 3 times: 0:00, 0:01 and 0:03.")
        self.assertEqual([moment.at for moment in dialog.seek_line._moments], [0.25, 1.5, 3.0])
        QTest.mouseClick(dialog.finds.buttons()[1], LEFT)
        self.assertTrue(wait_for(lambda: abs(dialog._begins - 1.65) <= 1 / RATE))  # a moment later, when it can really be seen
        self.assertEqual(self.said(dialog), "Found 3 times: 0:00, 0:01 and 0:03.")

    def test_the_answer_goes_when_the_question_changes(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.screen.finds = [1.5]
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "Found once: 0:01.")
        dialog.strictness.setValue(90)
        self.assertEqual((self.said(dialog), dialog.seek_line._moments), ("", []))
        self.attempt(dialog)
        self.assertEqual(len(self.screen.made), 1)  # the same picture as before
        self.assertEqual([cue.strictness for cue, _clip in self.screen.tried], [0.5, 0.9])

    def test_too_few_and_too_many(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "Not found. Draw the box tighter around the shape, or move the slider to the left.")
        self.screen.finds = [number / 4 for number in range(13)]
        self.attempt(dialog)
        self.assertEqual(
            self.said(dialog), "Found 13 times. Choose something that only appears for your own plays, or move the slider to the right."
        )
        self.assertEqual(len(dialog.seek_line._moments), 13)
        self.screen.finds.pop()
        self.attempt(dialog)
        self.assertEqual(len(dialog.finds.buttons()), 12)
        last = dialog.finds.buttons()[-1]
        self.assertLessEqual(last.geometry().right(), dialog.finds.width() + 3)  # they go on in the next line
        self.assertLessEqual(last.geometry().bottom(), dialog.finds.height())

    def test_trying_can_be_stopped(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.screen.finds = [1.0]
        self.screen.go_on.clear()
        QTest.mouseClick(dialog.try_button, LEFT)
        self.assertTrue(wait_for(lambda: dialog.bar.value() == 400))
        self.assertEqual(dialog.bar_words.text(), "40 %")
        self.assertFalse(dialog.try_button.isVisible())
        QTest.mouseClick(dialog.halt, LEFT)
        self.assertTrue(dialog.try_button.isVisible())
        self.assertTrue(wait_for(lambda: not dialog._searches))
        self.assertEqual((self.said(dialog), self.screen.stopped), ("", 1))
        self.screen.go_on.set()
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "Found once: 0:01.")
        self.assertEqual(self.screen.pictures(), ["new-1.png"])

    def test_a_new_box_ends_the_try_and_forgets_its_picture(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.screen.go_on.clear()
        QTest.mouseClick(dialog.try_button, LEFT)
        self.assertTrue(wait_for(lambda: self.screen.tried))
        QTest.keyClick(dialog.stage, Qt.Key.Key_Right)
        self.assertTrue(wait_for(lambda: not dialog._searches))
        self.assertEqual((self.said(dialog), self.screen.pictures()), ("", []))
        self.screen.go_on.set()
        self.attempt(dialog)
        self.assertEqual(self.screen.made[1][2][0], 401 / 640)
        self.assertEqual(self.screen.pictures(), ["new-2.png"])

    def test_a_picture_stays_as_long_as_somebody_looks_for_it(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.attempt(dialog)
        self.screen.go_on.clear()
        QTest.mouseClick(dialog.try_button, LEFT)
        self.assertTrue(wait_for(lambda: len(self.screen.tried) == 2))
        QTest.keyClick(dialog.stage, Qt.Key.Key_Right)
        self.assertEqual(self.screen.pictures(), ["new-1.png"])
        self.assertTrue(wait_for(lambda: not dialog._searches))
        self.assertEqual(self.screen.pictures(), [])

    def test_it_can_be_tried_on_another_clip(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        mine = dialog.cut_out.image().copy()
        dialog.clip_choice.setCurrentIndex(1)
        self.assertTrue(wait_for(lambda: dialog.playback.is_open() and dialog.stage._ready()))
        self.attempt(dialog)
        self.assertEqual([call[0] for call in self.screen.made], [self.one])  # cut out of the first clip
        self.assertEqual([clip for _cue, clip in self.screen.tried], [self.two])
        self.assertEqual(dialog.cut_out.image(), mine)

    # -------------------------------------------------------------- leaving

    def test_cancelling_forgets_what_was_made_for_trying(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        dialog.name.setText("Kill")
        self.attempt(dialog)
        self.assertEqual(self.screen.pictures(), ["new-1.png"])
        QTest.mouseClick(dialog.cancel, LEFT)
        self.assertEqual((dialog.result(), dialog.cue, self.screen.pictures()), (0, None, []))

    def test_closing_ends_a_running_try(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.screen.go_on.clear()
        QTest.mouseClick(dialog.try_button, LEFT)
        self.assertTrue(wait_for(lambda: self.screen.tried))
        (search,) = dialog._searches
        dialog.close()
        self.assertTrue(search.isFinished())
        self.assertEqual((dialog.isVisible(), self.screen.stopped, self.screen.pictures()), (False, 1, []))

    def test_quitting_the_app_ends_it_too(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.screen.go_on.clear()
        QTest.mouseClick(dialog.try_button, LEFT)
        self.assertTrue(wait_for(lambda: self.screen.tried))
        QtCore.QTimer.singleShot(0, self.app.quit)
        self.app.exec()
        self.assertEqual((dialog._searches, self.screen.stopped, self.screen.pictures()), ([], 1, []))

    # -------------------------------------------------------------- problems

    def test_a_refused_box_is_explained(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        dialog.name.setText("Kill")
        self.screen.refusal = ValueError("This area is nearly one colour.")
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "This area is nearly one colour.")
        dialog.strictness.setValue(60)
        QTest.mouseClick(dialog.save, LEFT)
        self.assertTrue(wait_for(lambda: self.said(dialog)))
        self.assertEqual((self.said(dialog), dialog.isVisible(), dialog.cue), ("This area is nearly one colour.", True, None))
        self.assertTrue(dialog.save.isEnabled())
        self.screen.refusal = None
        QTest.mouseClick(dialog.save, LEFT)
        self.assertTrue(wait_for(lambda: not dialog.isVisible()))
        self.assertIsNotNone(dialog.cue)

    def test_a_failed_try_is_explained(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        self.screen.problem = ValueError("Clipz can't read this clip.")
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "Clipz can't read this clip.")
        self.screen.problem = OSError("no space left")
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "That didn't work. no space left")

    def test_a_clip_that_is_gone_can_be_replaced_by_another(self) -> None:
        dialog = self.open(files=(Path(self.videos.name, "gone.mp4"), self.one))
        self.assertIn("no longer on the disk", dialog.stage._reason)
        drag(dialog.stage, QtCore.QPoint(200, 300), QtCore.QPoint(300, 400))
        self.assertIsNone(dialog.stage.box())
        dialog.clip_choice.setCurrentIndex(1)
        self.assertTrue(wait_for(dialog.stage._ready))
        self.draw(dialog)

    # -------------------------------------------------------------- an existing cue

    def test_an_existing_cue_can_be_tried_and_changed_at_once(self) -> None:
        old = self.existing(on=False)
        dialog = self.open(old)
        self.assertEqual(dialog.windowTitle(), "Change what Clipz looks for in Fallen Aces")
        self.assertEqual((dialog.name.text(), dialog.strictness.value()), ("Headshot", 80))
        self.assertEqual((dialog.cut_out.image().width(), dialog.cut_out.image().height()), (60, 20))
        self.screen.finds = [2.0]
        self.attempt(dialog)
        self.assertEqual(self.said(dialog), "Found once: 0:02.")
        dialog.strictness.setValue(30)
        QTest.mouseClick(dialog.save, LEFT)
        self.assertEqual(dialog.cue, Cue("Headshot", "old.png", (0.7, 0.1, 0.1, 0.05), 0.3, on=False))
        self.assertEqual((self.screen.made, self.screen.pictures()), ([], ["old.png"]))
        self.assertEqual(old.strictness, 0.8)  # the settings page decides what becomes of it

    def test_a_new_box_replaces_the_picture_and_undoing_can_bring_the_old_one_back(self) -> None:
        dialog = self.open(self.existing(on=False))
        self.draw(dialog)
        self.attempt(dialog)
        self.assertEqual(self.screen.pictures(), ["new-1.png", "old.png"])
        QTest.mouseClick(dialog.save, LEFT)
        assert dialog.cue is not None
        self.assertEqual((dialog.cue.name, dialog.cue.image, dialog.cue.strictness, dialog.cue.on), ("Headshot", "new-1.png", 0.8, False))
        self.assertEqual(self.screen.pictures(), ["new-1.png", "old.png"])  # the settings are not saved yet

    def test_cancelling_keeps_the_old_picture(self) -> None:
        dialog = self.open(self.existing())
        self.draw(dialog)
        self.attempt(dialog)
        dialog.reject()
        self.assertEqual((dialog.cue, self.screen.pictures()), (None, ["old.png"]))

    def test_the_old_picture_can_be_taken_back(self) -> None:
        dialog = self.open(self.existing())
        self.assertFalse(dialog.restore.isVisible())
        self.draw(dialog)
        self.attempt(dialog)
        QTest.mouseClick(dialog.restore, LEFT)
        self.assertEqual((dialog.cut_out.image().width(), dialog.stage.box(), dialog.restore.isVisible()), (60, None, False))
        self.assertEqual(self.screen.pictures(), ["old.png"])
        QTest.mouseClick(dialog.save, LEFT)
        assert dialog.cue is not None
        self.assertEqual(dialog.cue.image, "old.png")

    # -------------------------------------------------------------- the player and the keys

    def test_drawing_stops_the_clip_and_a_click_changes_nothing(self) -> None:
        dialog = self.open()
        self.draw(dialog)
        take = dialog._take
        QTest.keyClick(dialog.stage, Qt.Key.Key_Space)
        self.assertTrue(dialog.playback.is_playing())
        self.assertTrue(wait_for(lambda: dialog._begins > 0.2))
        QTest.mousePress(dialog.stage, LEFT, NONE, spot(dialog.stage, 460, 55))
        self.assertFalse(dialog.playback.is_playing())
        QTest.qWait(100)  # a last picture may still arrive
        QTest.mouseRelease(dialog.stage, LEFT, NONE, spot(dialog.stage, 460, 55))
        self.assertIs(dialog._take, take)

    def test_comma_and_period_go_from_picture_to_picture(self) -> None:
        dialog = self.open()
        QTest.keyClick(dialog.stage, Qt.Key.Key_Period)
        self.assertTrue(wait_for(lambda: abs(dialog._begins - 1 / RATE) < 0.005))
        QTest.keyClick(dialog.stage, Qt.Key.Key_Comma)
        self.assertTrue(wait_for(lambda: dialog._begins < 0.005))
        QTest.keyClicks(dialog.name, "a, b. c")
        self.assertEqual(dialog.name.text(), "a, b. c")
        self.assertFalse(dialog.playback.is_playing())

    def test_the_ring_is_only_there_for_the_keyboard(self) -> None:
        dialog = self.open()
        dialog.activateWindow()
        self.assertTrue(wait_for(dialog.stage.hasFocus))
        edge = lambda: dialog.stage.grab().toImage().pixelColor(0, 20).lightness()  # noqa: E731
        self.assertEqual(edge(), 0)
        QTest.keyClick(dialog.stage, Qt.Key.Key_Tab)
        QTest.keyClick(dialog.play_button, Qt.Key.Key_Backtab, SHIFT)
        self.assertTrue(dialog.stage.hasFocus())
        self.assertEqual(edge(), 255)
        QTest.mouseClick(dialog.stage, LEFT, NONE, QtCore.QPoint(5, 5))
        self.assertEqual(edge(), 0)

    def test_everything_can_be_reached_with_the_tab_key(self) -> None:
        dialog = self.open(self.existing())
        self.draw(dialog)
        self.screen.finds = [0.5, 1.0]
        self.attempt(dialog)
        dialog.activateWindow()
        dialog.stage.setFocus()
        reached = [dialog.stage]
        for _ in range(20):
            QTest.keyClick(dialog.focusWidget() or dialog, Qt.Key.Key_Tab)
            now = dialog.focusWidget()
            if now is dialog.stage:
                break
            reached.append(now)
        self.assertEqual(reached, [
            dialog.stage, dialog.play_button, dialog.back_button, dialog.next_button, dialog.seek_line, dialog.clip_choice, dialog.restore,
            dialog.name, dialog.strictness, dialog.try_button, *dialog.finds.buttons(), dialog.cancel, dialog.save,
        ])  # fmt: skip
        for widget in reached:
            self.assertTrue(widget.accessibleName() or getattr(widget, "text", str)() or widget is dialog.name, widget)


if __name__ == "__main__":
    unittest.main()
