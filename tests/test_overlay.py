"""The in-game overlay: what it says about a session, how it opens and closes, and what it asks the app to do."""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from clipz import catalog, overlay
from clipz.config import load_config

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtTest import QTest
except ImportError:
    QtWidgets = None  # type: ignore[assignment]

CS2 = "Counter-Strike 2"
MINUTE = 60.0


def clip(number: int, saved_at: float, trigger: str = "Manual", **more: Any) -> dict[str, Any]:
    """A clip as the library has it. Its file doesn't exist unless the test makes one."""
    row = {
        "id": number, "filepath": f"/nowhere/clip_{number}.mp4", "filename": f"clip_{number}.mp4", "game": CS2,
        "trigger_type": trigger, "created_at": saved_at, "duration_sec": 20.0, "size_bytes": 5_000_000, "width": 1920,
        "height": 1080, "fps": 60.0, "audio_tracks": 2, "thumbnail_path": "", "favorite": 0, "tags": "", "notes": "",
        "viewed_at": 0.0, "marks": "", "edit": "",
    }  # fmt: skip
    row.update(more)
    return row


class OwnFolders(unittest.TestCase):
    """Nothing here may touch the settings, clips or recorder of whoever runs the tests."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="clipz_overlay_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        own = {f"XDG_{name}": str(self.root / name.lower()) for name in ("CONFIG_HOME", "DATA_HOME", "CACHE_HOME", "RUNTIME_DIR")}
        environment = mock.patch.dict(os.environ, own)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CLIPZ_CONFIG", "CACHYCLIP_CONFIG", "DBUS_SESSION_BUS_ADDRESS", "CLIPZ_OVERLAY"):
            os.environ.pop(name, None)


class SaveFromOverlayTest(OwnFolders):
    """A clip saved in the overlay ends when the overlay opened."""

    def save(self, seconds: int | None, open_for: float | None, **more: Any) -> dict[str, Any]:
        opened_at = None if open_for is None else time.time() - open_for
        with mock.patch("clipz.recorder.trigger_save_clip", return_value=True) as trigger:
            self.assertTrue(overlay.save_from_overlay(seconds, opened_at, **more))
        trigger.assert_called_once()
        return trigger.call_args.kwargs

    def test_the_time_the_overlay_was_open_is_cut_off(self) -> None:
        asked = self.save(30, 8.0)
        self.assertAlmostEqual(asked["tail"], 8.15, delta=0.5)
        self.assertAlmostEqual(asked["lookback"] - asked["tail"], 30.0)

    def test_everything_means_the_whole_buffer(self) -> None:
        asked = self.save(None, 5.0)
        self.assertAlmostEqual(asked["lookback"] - asked["tail"], float(load_config()["recorder"]["replay_seconds"]))

    def test_plain_clip_when_nothing_has_to_be_cut(self) -> None:
        for open_for in (None, 0.1, 10_000.0):  # not opened, only just opened, open for longer than the buffer
            with self.subTest(open_for=open_for):
                asked = self.save(30, open_for)
                self.assertEqual(asked["seconds"], 30)
                self.assertNotIn("tail", asked)

    def test_the_game_goes_along(self) -> None:
        self.assertEqual(self.save(None, 5.0, game=CS2)["game_override"], CS2)
        self.assertIsNone(self.save(None, 5.0)["game_override"])


@unittest.skipIf(QtWidgets is None, "PyQt6 is not installed")
class SessionTest(unittest.TestCase):
    """Which clips and bookmarks belong to the evening that is going on."""

    def setUp(self) -> None:
        self.now = dt.datetime(2026, 11, 20, 21, 0).timestamp()

    def ago(self, minutes: float) -> float:
        return self.now - minutes * MINUTE

    def test_game_in_the_recorder_status(self) -> None:
        from clipz.ui.overlay_session import game_in

        self.assertEqual(game_in(None), "")
        self.assertEqual(game_in({"recorder": {"game": "Rocket League"}}), "Rocket League")
        self.assertEqual(game_in({"stale": True, "recorder": {"game": "Rocket League"}}), "")
        spoke = {"autoclip": {"gsi": {"last_game": CS2, "last_payload_at": self.ago(0.1)}}}
        self.assertEqual(game_in(spoke, self.now), CS2)
        self.assertEqual(game_in(spoke, self.now + 3600), "")

    def test_elapsed_time_of_ps(self) -> None:
        from clipz.ui.overlay_session import parse_elapsed

        for text, seconds in (("00:09", 9), ("02:14", 134), ("1:02:14", 3734), (" 3-01:02:14\n", 262934)):
            self.assertEqual(parse_elapsed(text), seconds)

    def test_a_running_game_gets_its_clips_of_this_evening(self) -> None:
        from clipz.ui.overlay_session import Playing, sitting

        clips = [clip(1, self.ago(5)), clip(2, self.ago(50)), clip(3, self.ago(20), game="Rocket League"), clip(4, self.ago(2000))]
        marks = [{"created_at": self.ago(30), "game": CS2}, {"created_at": self.ago(3000), "game": CS2}]
        found = sitting(catalog.Library(clips), marks, Playing(CS2, self.ago(70)), self.now)
        assert found is not None
        self.assertTrue(found.live)
        self.assertEqual([each["id"] for each in found.clips], [2, 3, 1])  # clip 3 was saved while this game ran
        self.assertEqual(found.start, self.ago(70))
        self.assertEqual(len(found.bookmarks), 1)

    def test_a_restarted_game_keeps_the_evening(self) -> None:
        from clipz.ui.overlay_session import Playing, facts, sitting

        found = sitting(catalog.Library([clip(1, self.ago(40))]), [], Playing(CS2, self.ago(3)), self.now)
        assert found is not None
        self.assertEqual([each["id"] for each in found.clips], [1])
        self.assertLess(found.start, self.ago(40))
        self.assertEqual(facts(found, self.now), ["40m so far", "1 clip"])

    def test_without_a_game_the_last_session_is_shown(self) -> None:
        from clipz.ui.overlay_session import Playing, facts, sitting

        clips = [clip(1, self.ago(500)), clip(2, self.ago(490)), clip(3, self.ago(5000))]
        found = sitting(catalog.Library(clips), [], Playing(), self.now)
        assert found is not None
        self.assertFalse(found.live)
        self.assertEqual([each["id"] for each in found.clips], [1, 2])
        self.assertTrue(facts(found, self.now)[0].startswith("Last session "))
        self.assertIsNone(sitting(catalog.Library([]), [], Playing(), self.now))
        self.assertIsNone(sitting(None, [], Playing(), self.now))

    def test_words(self) -> None:
        from clipz.ui.overlay_session import counted, span_text

        self.assertEqual([span_text(s) for s in (59, 720, 3600, 4320)], ["0m", "12m", "1h", "1h 12m"])
        self.assertEqual([counted(n, "clip") for n in (0, 1, 2)], ["0 clips", "1 clip", "2 clips"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "how gpu-screen-recorder's recording is found on Linux")
    def test_an_open_recording_is_recognised(self) -> None:
        from clipz.ui.overlay_session import recording_since

        self.assertIsNone(recording_since(None))
        self.assertIsNone(recording_since({"recorder": {"pid": None}}))
        self.assertEqual(recording_since({"recorder": {"recording_since": 1234.5}}), 1234.5)
        self.assertIsNone(recording_since({"recorder": {"pid": os.getpid()}}))


@unittest.skipIf(QtWidgets is None, "PyQt6 is not installed")
class LayoutTest(unittest.TestCase):
    def test_pictures_stay_near_their_moment_without_touching(self) -> None:
        from clipz.ui.overlay_reel import spread

        self.assertEqual(spread([500.0], 200, 14, 0, 1000), [400.0])
        self.assertEqual(spread([10.0], 200, 14, 0, 1000), [0.0])
        self.assertEqual(spread([990.0], 200, 14, 0, 1000), [800.0])
        for centres in ([100.0, 110.0, 120.0], [500.0, 505.0, 900.0], [980.0, 985.0, 990.0]):
            edges = spread(centres, 200, 14, 0, 1000)
            self.assertGreaterEqual(edges[0], 0.0)
            self.assertLessEqual(edges[-1] + 200, 1000.0)
            for left, right in zip(edges, edges[1:]):
                self.assertGreaterEqual(right - left, 213.999)

    def test_what_is_said_before_the_first_clip(self) -> None:
        from clipz.ui.overlay_reel import empty_text

        self.assertIn("Alt+F10", empty_text(60, "Alt+F10"))
        self.assertIn("last 60 seconds", "".join(empty_text(60, "Alt+F10")))
        self.assertIn("Save clip keeps", "".join(empty_text(60, "")))
        self.assertIn("Turn on the replay buffer", "".join(empty_text(0, "Alt+F10")))


@unittest.skipIf(QtWidgets is None, "PyQt6 is not installed")
class OverlayTest(OwnFolders):
    """The whole overlay, on Qt's screenless platform."""

    def setUp(self) -> None:
        super().setUp()
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        from clipz.ui import motion, overlay_window
        from clipz.ui.art import ArtStore
        from clipz.ui.gameart import GameArt
        from clipz.ui.overlay_session import Playing

        self.addCleanup(motion.set_enabled, motion.enabled())
        motion.set_enabled(False)
        self.playing = Playing()
        finds = mock.patch.object(overlay_window, "look", lambda _cfg, _front=0: self.playing)
        finds.start()
        self.addCleanup(finds.stop)

        self.now = time.time()
        self.art, self.games = ArtStore(), GameArt()
        self.addCleanup(self.games.shutdown)
        self.addCleanup(self.art.shutdown)
        self.overlay = overlay_window.GameOverlay(self.art, self.games)
        self.addCleanup(self.overlay.shutdown)
        self.heard: list[tuple[str, Any]] = []
        for name in ("action_requested", "clip_requested", "clip_watched", "list_toggled", "opened", "closed"):
            getattr(self.overlay, name).connect(lambda *args, name=name: self.heard.append((name, args[0] if args else None)))
        self.cfg = load_config()
        self.cfg["shortcuts"].update(
            global_enabled=True, toggle_overlay="Alt+F6", save_clip="Alt+F10", screenshot="Alt+F7", bookmark="Alt+F8"
        )
        self.overlay.set_config(self.cfg)

    # -------------------------------------------------------------- helpers

    def tell(self, game: str = CS2, *, minutes: float = 30.0, running: bool = True, busy: bool = False, **recorder: Any) -> None:
        """What the background recorder says, as the window passes it on every two seconds."""
        status = {
            "started_at": time.time() - minutes * MINUTE, "stale": False,
            "recorder": {"state": "recording", "running": True, "pid": None, "game": game, "replay_seconds": 60, **recorder},
            "autoclip": {"enabled": True, "gsi": {}, "watchers": []},
        }  # fmt: skip
        ready = ("Ready", "Keeping the last 60 seconds.", "ok") if running else ("Off", "Turn it on to keep your game ready.", "off")
        self.overlay.set_status(status if running else None, ready, ("On", "Waiting.", "ok"), running=running, busy=busy)

    def fill(self, *clips: dict[str, Any]) -> list[dict[str, Any]]:
        rows = list(clips) or [
            clip(3, self.now - 4 * MINUTE, "Ace"), clip(2, self.now - 9 * MINUTE), clip(1, self.now - 15 * MINUTE, "TripleKill"),
        ]  # fmt: skip
        self.overlay.set_library(catalog.Library(rows))
        self.overlay.set_bookmarks([{"id": 1, "created_at": self.now - 7 * MINUTE, "game": CS2, "label": "Highlight"}])
        return rows

    def open(self) -> Any:
        self.overlay.open()
        self.app.processEvents()
        return self.overlay._stage

    def names(self) -> list[str]:
        return [name for name, _what in self.heard]

    def said(self) -> list[str]:
        messages = self.overlay._messages
        return messages.titles() if messages is not None else []

    def wait_for(self, what: Any, seconds: float = 5.0) -> bool:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if what():
                return True
            QTest.qWait(10)
        return bool(what())

    # -------------------------------------------------------------- opening and closing

    def test_open_close_and_open_again(self) -> None:
        self.assertFalse(self.overlay.is_open())
        self.overlay.dismiss()  # nothing to do yet
        before = time.time()
        for _round in range(3):
            self.overlay.toggle()
            self.assertTrue(self.overlay.is_open())
            self.assertTrue(self.overlay._stage.isVisible())
            self.overlay.toggle()
            self.assertFalse(self.overlay.is_open())
            self.assertFalse(self.overlay._stage.isVisible())
        self.assertGreaterEqual(self.overlay.opened_at, before)
        self.assertEqual(self.names(), ["opened", "closed"] * 3)

    def test_closed_overlay_does_nothing(self) -> None:
        self.fill()
        self.tell()
        self.open()
        self.overlay.dismiss()
        self.app.processEvents()
        ticking = [timer for timer in self.overlay._stage.findChildren(QtCore.QTimer) if timer.isActive()]
        self.assertEqual(ticking, [])

    def test_escape_goes_back_to_the_game(self) -> None:
        stage = self.open()
        QTest.keyClick(stage, QtCore.Qt.Key.Key_Escape)
        self.assertFalse(self.overlay.is_open())

    def test_a_click_on_the_game_closes_and_a_click_on_a_panel_does_not(self) -> None:
        self.tell()
        self.fill()
        stage = self.open()
        QTest.mouseClick(stage, QtCore.Qt.MouseButton.LeftButton, pos=stage.header.geometry().center())
        self.assertTrue(self.overlay.is_open())
        between = (stage.header.geometry().bottom() + stage.reel.geometry().top()) // 2
        QTest.mouseClick(stage, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(stage.width() // 2, between))
        self.assertFalse(self.overlay.is_open())

    def test_the_hotkey_works_inside_when_the_system_does_not_know_it(self) -> None:
        stage = self.open()
        QTest.keyClick(stage, QtCore.Qt.Key.Key_F6, QtCore.Qt.KeyboardModifier.AltModifier)
        self.assertFalse(self.overlay.is_open())

    def test_quitting_the_app_is_not_held_up(self) -> None:
        stage = self.open()
        event = QtGui.QCloseEvent()
        QtWidgets.QApplication.sendEvent(stage, event)
        self.assertTrue(event.isAccepted())

    def test_it_can_be_shut_down_while_open(self) -> None:
        self.fill()
        self.open()
        self.overlay.shutdown()
        self.overlay.shutdown()
        self.assertFalse(self.overlay.is_open())

    # -------------------------------------------------------------- what it shows

    def test_header_and_clips_of_the_running_game(self) -> None:
        self.fill()
        self.tell(CS2)
        stage = self.open()
        self.assertEqual(self.overlay.current_game(), CS2)
        self.assertEqual(stage.header.title(), CS2)
        self.assertIn("3 clips", stage.header.facts())
        self.assertIn("1 bookmark", stage.header.facts())
        self.assertEqual([tile.clip["id"] for tile in stage.reel.tiles()], [1, 2, 3])

    def test_the_game_is_found_without_the_recorder(self) -> None:
        from clipz.ui.overlay_session import Playing

        self.playing = Playing("Rocket League", self.now - 600)
        stage = self.open()
        self.assertTrue(self.wait_for(lambda: stage.header.title() == "Rocket League"))
        self.assertEqual(self.overlay.current_game(), "Rocket League")

    def test_nothing_running_and_nothing_saved(self) -> None:
        stage = self.open()
        self.assertEqual(self.overlay.current_game(), "")
        self.assertEqual(stage.reel.tiles(), [])
        self.assertTrue(stage.header.title())

    def test_news_reach_the_open_overlay(self) -> None:
        rows = self.fill()
        self.tell()
        stage = self.open()
        self.fill(clip(9, time.time(), "QuadKill"), *rows)
        self.assertEqual([tile.clip["id"] for tile in stage.reel.tiles()], [1, 2, 3, 9])
        self.fill(rows[1])
        self.assertEqual([tile.clip["id"] for tile in stage.reel.tiles()], [2])

    def test_every_size_of_screen(self) -> None:
        self.fill()
        self.tell()
        stage = self.open()
        self.overlay._watch(self.overlay._library.clips[0])
        for width, height in ((1280, 720), (1920, 1080), (2560, 1440), (1080, 1920), (1440, 2560), (3440, 1440), (1024, 768)):
            with self.subTest(size=f"{width}x{height}"):
                stage.resize(width, height)
                stage.grab()
                room = stage.rect()
                parts = [stage.header.geometry(), stage.player.geometry(), stage.reel.geometry(), stage.dock.geometry()]
                for part in parts:
                    self.assertTrue(room.contains(part), part)
                for upper, lower in zip(parts, parts[1:]):
                    self.assertFalse(upper.intersects(lower), (upper, lower))
                buttons = [button.geometry() for button in stage.dock.buttons()]
                for left, right in zip(buttons, buttons[1:]):
                    self.assertLessEqual(left.right(), right.left())

    # -------------------------------------------------------------- the actions

    def test_every_action_is_asked_for(self) -> None:
        self.fill()
        self.tell()
        for action in ("save", "save_30s", "screenshot", "bookmark"):
            with self.subTest(action=action):
                stage = self.open()
                self.overlay._allow_saving()
                self.heard.clear()
                stage.dock.button(action).click()
                self.assertEqual(self.heard, [("action_requested", action)])
                self.assertTrue(self.overlay.is_open())
        self.heard.clear()
        stage.dock.replay.click()
        self.assertEqual(self.heard, [("action_requested", "toggle_replay")])

    def test_going_to_the_app_closes_the_overlay_first(self) -> None:
        for action in ("open_clips", "open_app", "open_settings"):
            with self.subTest(action=action):
                stage = self.open()
                self.heard.clear()
                stage.dock.button(action).click()
                self.assertEqual(self.heard, [("closed", None), ("action_requested", action)])

    def test_a_recording_starts_after_the_overlay_is_gone(self) -> None:
        self.tell()
        stage = self.open()
        self.heard.clear()
        stage.dock.button("toggle_recording").click()
        self.assertEqual(self.names(), ["closed"])
        self.assertTrue(self.wait_for(lambda: ("action_requested", "toggle_recording") in self.heard))

    def test_a_running_recording_is_stopped_from_the_overlay(self) -> None:
        self.tell(recording_since=time.time() - 65)
        stage = self.open()
        self.heard.clear()
        stage.dock.button("toggle_recording").click()
        self.assertEqual(self.heard, [("action_requested", "toggle_recording")])
        self.assertTrue(self.overlay.is_open())

    def test_saving_is_only_offered_when_there_is_something_to_save(self) -> None:
        self.tell(running=False)
        stage = self.open()
        self.assertFalse(stage.dock.button("save").isEnabled())
        self.tell()
        self.assertTrue(stage.dock.button("save").isEnabled())
        stage.dock.button("save").click()
        self.assertFalse(stage.dock.button("save").isEnabled(), "a second click would only make a copy")
        self.overlay.notify("Could not save the clip", "error")
        self.assertTrue(stage.dock.button("save").isEnabled())
        self.overlay.opened_at -= 100  # by now the whole buffer shows this overlay
        self.tell()
        self.assertFalse(stage.dock.button("save").isEnabled())

    def test_the_switch_waits_for_the_recorder(self) -> None:
        self.tell(running=False)
        stage = self.open()
        self.assertFalse(stage.dock.replay.isChecked())
        self.tell(running=False, busy=True)
        self.assertFalse(stage.dock.replay.isEnabled())
        self.tell()
        self.assertTrue(stage.dock.replay.isEnabled())
        self.assertTrue(stage.dock.replay.isChecked())

    # -------------------------------------------------------------- the keyboard

    def test_arrow_keys_reach_everything(self) -> None:
        self.fill()
        self.tell()
        stage = self.open()
        keys = QtCore.Qt.Key
        stage.reel.tiles()[1].setFocus()
        QTest.keyClick(stage.focusWidget(), keys.Key_Right)
        self.assertIs(stage.focusWidget(), stage.reel.tiles()[2])
        QTest.keyClick(stage.focusWidget(), keys.Key_Down)
        self.assertIn(stage.focusWidget(), stage.dock.buttons())
        QTest.keyClick(stage.focusWidget(), keys.Key_Up)
        self.assertIn(stage.focusWidget(), stage.reel.tiles())
        QTest.keyClick(stage.focusWidget(), keys.Key_Return)
        self.assertIn("clip_watched", self.names())

    # -------------------------------------------------------------- watching

    def test_watching_a_clip_whose_file_is_gone(self) -> None:
        rows = self.fill()
        self.tell()
        stage = self.open()
        stage.reel.tiles()[0].click()
        self.assertEqual(self.heard[-1], ("clip_watched", rows[2]))
        self.assertTrue(stage.player.isVisible())
        self.assertFalse(stage.player.is_playing())
        QTest.qWait(50)
        stage.player.after.click()
        self.assertEqual(stage.player.clip()["id"], 2)
        stage.player.star.click()
        self.assertEqual(self.heard[-1][0], "list_toggled")
        self.fill(rows[0], dict(rows[1], favorite=1), rows[2])
        self.assertIn("Remove", stage.player.star.accessibleName())
        stage.player.close_.click()
        self.assertFalse(stage.player.isVisible())
        self.assertTrue(self.overlay.is_open())

    def test_a_deleted_clip_leaves_the_player(self) -> None:
        rows = self.fill()
        stage = self.open()
        self.overlay._watch(rows[0])
        self.fill(rows[1])
        self.assertIsNone(stage.player.clip())
        self.assertFalse(stage.player.isVisible())

    def test_watching_in_the_app(self) -> None:
        rows = self.fill()
        stage = self.open()
        self.overlay._watch(rows[0])
        self.heard.clear()
        stage.player.external.click()
        self.assertEqual(self.heard, [("closed", None), ("clip_requested", rows[0])])
        self.assertIsNone(stage.player.clip(), "nothing keeps playing behind the game")

    # -------------------------------------------------------------- messages

    def test_results_are_told_where_the_player_looks(self) -> None:
        self.assertTrue(self.overlay.notify("Clip saved", "success", "save_clip"))
        self.assertEqual(self.said(), ["Clip saved"])
        stage = self.open()
        self.assertEqual(self.said(), [], "the overlay takes over")
        self.assertTrue(self.overlay.notify("Bookmark added", "success"))
        self.assertEqual(stage.notice.text(), "Bookmark added")
        self.assertEqual(self.said(), [])

    def test_the_result_replaces_the_announcement(self) -> None:
        self.overlay.notify("Saving your clip", "info", "save_clip")
        self.overlay.notify("Clip saved", "success", "save_clip")
        self.assertEqual(self.said(), ["Clip saved"])
        self.overlay.notify("Screenshot saved", "success", "screenshot")
        self.assertEqual(self.said(), ["Screenshot saved", "Clip saved"])

    def test_messages_never_take_the_keyboard_or_the_mouse(self) -> None:
        self.overlay.show_auto_clip_event(CS2, "Ace")
        flags = self.overlay._messages.windowFlags()
        self.assertTrue(flags & QtCore.Qt.WindowType.WindowTransparentForInput)
        self.assertTrue(flags & QtCore.Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(self.overlay._messages.testAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating))

    def test_auto_clips_of_every_game(self) -> None:
        for label, words in (
            ("TripleKill", "Triple kill clipped"), ("Goal", "Goal clipped"), ("Epic save", "Epic save clipped"),
            ("Pentakill", "Pentakill clipped"), ("Victory", "Victory clipped"), ("BombDefused", "Bomb defused"),
        ):  # fmt: skip
            with self.subTest(label=label):
                self.overlay.show_auto_clip_event("Some Game", label)
                self.assertEqual(self.said()[0], words)
                self.overlay._messages.grab()
        self.cfg["overlay"]["show_auto_clip_events"] = False
        self.overlay._messages.clear()
        self.overlay.show_auto_clip_event("Some Game", "Goal")
        self.assertEqual(self.said(), [])

    def test_an_auto_clip_while_the_overlay_is_open(self) -> None:
        stage = self.open()
        self.overlay.show_auto_clip_event(CS2, "Ace")
        self.assertEqual(stage.notice.text(), "Ace clipped")

    def test_the_overlay_introduces_itself_once_per_game(self) -> None:
        from clipz.ui.marks import key_text

        self.tell("")
        self.tell(CS2)
        self.overlay._show_hint(CS2)
        self.assertEqual(self.said(), [f"Press {key_text('Alt+F6')} to open the overlay"])
        self.overlay._messages.clear()
        with mock.patch.object(QtCore.QTimer, "singleShot") as later:
            self.tell("")
            self.tell(CS2)  # restarted a moment later
            later.assert_not_called()
            self.tell("Rocket League")
            later.assert_called_once()

    def test_no_introduction_when_it_would_be_wrong(self) -> None:
        self.tell("")
        self.tell(CS2)
        self.overlay._show_hint("Rocket League")  # that one is closed again
        self.assertEqual(self.said(), [])
        for section, option, value in (("overlay", "show_game_hint", False), ("shortcuts", "global_enabled", False), ("shortcuts", "toggle_overlay", "")):
            with self.subTest(option=option), mock.patch.dict(self.cfg[section], {option: value}):
                self.overlay._show_hint(CS2)
                self.assertEqual(self.said(), [])

    def test_corners(self) -> None:
        self.overlay.show_auto_clip_event(CS2, "Ace")
        for corner in ("top-left", "bottom-left", "bottom-right", "nonsense"):
            self.cfg["overlay"]["corner"] = corner
            self.overlay.set_config(self.cfg)
            self.overlay.show_auto_clip_event(CS2, "Ace")
            self.assertEqual(self.said(), ["Ace clipped"])

    # -------------------------------------------------------------- screenshots

    def test_a_screenshot_does_not_show_the_overlay(self) -> None:
        stage = self.open()
        self.heard.clear()
        seen: list[bool] = []
        self.overlay.prepare_screenshot(lambda: seen.append(stage.isVisible()))
        self.assertTrue(self.wait_for(lambda: bool(seen)))
        self.assertEqual(seen, [False])
        self.assertTrue(self.overlay.is_open(), "it is only out of the picture")
        self.overlay.notify("Taking a screenshot", "info")
        self.assertFalse(stage.isVisible())
        self.overlay.notify("Screenshot saved", "success", "screenshot")
        self.assertTrue(stage.isVisible())
        self.assertEqual(stage.notice.text(), "Screenshot saved")
        self.assertEqual(self.heard, [])

    def test_a_screenshot_while_playing(self) -> None:
        taken: list[int] = []
        self.overlay.prepare_screenshot(lambda: taken.append(1))
        self.assertEqual(taken, [1], "nothing was in the way")
        self.overlay.notify("Clip saved", "success")
        self.overlay.prepare_screenshot(lambda: taken.append(2))
        self.assertTrue(self.wait_for(lambda: taken == [1, 2]))
        self.assertEqual(self.said(), [])


@unittest.skipIf(QtWidgets is None, "PyQt6 is not installed")
class SurfaceTest(OwnFolders):
    def test_every_desktop_gets_a_surface(self) -> None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        from clipz.ui import overlay_surface

        self.assertEqual(overlay_surface.pick().name, "window")
        with mock.patch.object(overlay_surface, "_layer_shell", return_value=None), mock.patch.object(
            QtGui.QGuiApplication, "platformName", return_value="wayland"
        ):
            found = overlay_surface.pick()
        self.assertEqual((found.name, found.corners), ("wayland", False))

    def test_the_protocols_of_no_desktop_at_all(self) -> None:
        from clipz.ui import overlay_surface

        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "nothing-here", "XDG_RUNTIME_DIR": str(self.root)}):
            os.environ.pop("WAYLAND_SOCKET", None)
            self.assertEqual(overlay_surface.wayland_globals.__wrapped__(), set())


if __name__ == "__main__":
    unittest.main()
