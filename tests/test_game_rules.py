"""Auto-clipping per game: the list in the settings, what it stores, and how the window names the game being played."""

from __future__ import annotations

import copy
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from clipz import games_live
from clipz.config import DEFAULT_CONFIG
from clipz.games_live import Cue, in_words, screen, settings_for

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtTest import QTest

    from clipz.ui import game_rules
    from clipz.ui.game_rules import GameRules
    from clipz.ui.gameart import GameArt
    from clipz.ui.settings_page import SettingsPage
    from clipz.ui.status import describe_autoclip
except ImportError as exc:
    raise unittest.SkipTest(f"PyQt6 unavailable: {exc}") from exc

LEFT = QtCore.Qt.MouseButton.LeftButton
SPACE = QtCore.Qt.Key.Key_Space
HERE = next(each for each in games_live.PROFILES if each.name == "Minecraft")  # runs on all three systems


def needs(name: str, state: str) -> Any:
    """What clipz.integrations says about a game that needs a file in its folder."""
    return SimpleNamespace(name=name, found=state != "not_installed", state=state)


class RulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.art = GameArt()
        self.rules = GameRules(self.art)
        self.rules.resize(800, 900)
        self.cfg = copy.deepcopy(DEFAULT_CONFIG)
        self.rules.load(self.cfg)
        self.edits = 0
        self.rules.edited.connect(self._count)
        self.rules.show()
        self.addCleanup(self.rules.deleteLater)

    def _count(self) -> None:
        self.edits += 1

    def _names(self, layout: QtWidgets.QVBoxLayout) -> list[str]:
        return [layout.itemAt(index).widget().game for index in range(layout.count())]

    def yours(self) -> list[str]:
        return self._names(self.rules._yours_rows)

    def stored(self) -> dict[str, Any]:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        self.rules.store(cfg)
        return cfg

    def open(self, game: str) -> game_rules.GameRow:
        self.rules.show_game(game)
        QTest.qWait(10)
        row = self.rules.row(game)
        assert row is not None and row.body is not None
        return row

    # -------------------------------------------------------------- which games there are

    def test_installed_games_come_first_and_the_others_wait_behind_a_button(self) -> None:
        self.assertEqual(self.yours(), [])
        self.assertFalse(self.rules._note.isHidden())
        self.rules.set_found(["ELDEN RING", "Minecraft"], [needs("Counter-Strike 2", "installed"), needs("Dota 2", "not_installed")])
        self.assertEqual(self.yours(), ["Counter-Strike 2", "Minecraft", "ELDEN RING"])  # the ones that report plays lead
        self.assertTrue(self.rules._note.isHidden())
        others = self._names(self.rules._others_rows)
        self.assertIn("Dota 2", others)
        self.assertEqual(len(others) + 2, len(games_live.PROFILES))
        self.assertTrue(self.rules.row("Dota 2").isHidden())
        QTest.mouseClick(self.rules.more, LEFT)
        self.assertFalse(self.rules.row("Dota 2").isHidden())

    def test_games_with_clips_are_yours_too_but_the_desktop_is_no_game(self) -> None:
        self.rules.set_played(["Counter-Strike: Global Offensive", "Desktop", "skate."])
        self.assertEqual(self.yours(), ["Counter-Strike 2", "skate."])

    def test_the_game_being_played_moves_to_the_top(self) -> None:
        self.rules.set_found(["ELDEN RING", "Minecraft"], [])
        self.rules.set_live("ELDEN RING", None)
        self.assertEqual(self.yours(), ["ELDEN RING", "Minecraft"])
        self.assertEqual(self.rules.row("ELDEN RING").head._state, "Playing now")
        self.rules.set_live("", None)
        self.assertEqual(self.yours(), ["Minecraft", "ELDEN RING"])
        self.assertEqual(self.rules.row("ELDEN RING").head._state, "")

    def test_what_is_wrong_with_the_running_game_is_said_in_its_row(self) -> None:
        self.rules.set_found(["Minecraft"], [])
        self.rules.set_live("Minecraft", {"game": "Minecraft", "heard_at": None, "problem": "The log can't be read."})
        row = self.open("Minecraft")
        self.assertEqual(row.head._state, "Needs attention")
        self.assertIn("The log can't be read.", [label.text() for label in row.body.findChildren(QtWidgets.QLabel)])
        self.rules.set_live("Minecraft", {"game": "Minecraft", "heard_at": time.time(), "problem": ""})
        self.assertEqual(row.head._state, "Playing now")
        self.assertNotIn("The log can't be read.", [label.text() for label in row.body.findChildren(QtWidgets.QLabel)])

    # -------------------------------------------------------------- choosing

    def test_a_tick_is_stored_and_back_at_the_default_nothing_is(self) -> None:
        row = self.open(HERE.name)
        play = HERE.plays[0]
        QTest.mouseClick(row.ticks.ticks[play.key], LEFT)
        self.assertEqual(self.edits, 1)
        self.assertEqual(settings_for(self.stored(), HERE.name).catches(play.key), not play.on)
        QTest.keyClick(row.ticks.ticks[play.key], SPACE)
        self.assertEqual(self.stored()["autoclip"]["games"], {})

    def test_a_game_can_be_turned_off(self) -> None:
        row = self.open(HERE.name)
        QTest.mouseClick(row.head.switch, LEFT)
        self.assertEqual(row.head._summary, "Off")
        self.assertFalse(row.body.isEnabled())
        self.assertFalse(settings_for(self.stored(), HERE.name).enabled)
        self.rules.load(self.cfg)  # undo
        self.assertTrue(row.body.isEnabled())
        self.assertTrue(row.head.switch.isChecked())

    def test_times_of_a_game_replace_the_usual_ones(self) -> None:
        row = self.open(HERE.name)
        before, after = row.body.findChildren(game_rules.Number)
        self.assertEqual(before.text(), "As usual")
        before.setValue(25)
        after.setValue(9)
        kept = settings_for(self.stored(), HERE.name)
        self.assertEqual((kept.before, kept.after), (25, 9))

    def test_a_game_that_reports_nothing_gets_its_switch_once_there_is_something_to_switch(self) -> None:
        with mock.patch.object(game_rules, "LOUD_WORKS_HERE", True):
            row = self.open("ELDEN RING")
            self.assertIn("ELDEN RING", self.yours())
            self.assertIsNone(row.ticks)
            self.assertTrue(row.head.switch.isHidden())
            loud = next(each for each in row.body.findChildren(game_rules.ToggleSwitch))
            QTest.mouseClick(loud, LEFT)
            self.assertFalse(row.head.switch.isHidden())
            self.assertTrue(settings_for(self.stored(), "ELDEN RING").loud)

    def test_defaults_bring_back_the_plays_and_keep_what_was_taught(self) -> None:
        row = self.open(HERE.name)
        row.add_cue(Cue("Victory", "/nowhere/victory.png", (0.4, 0.1, 0.2, 0.1)))
        QTest.mouseClick(row.ticks.ticks[HERE.plays[0].key], LEFT)
        reset = next(each for each in row.body.findChildren(QtWidgets.QPushButton) if each.text() == "Use the defaults")
        QTest.mouseClick(reset, LEFT)
        kept = settings_for(self.stored(), HERE.name)
        self.assertEqual(kept.catches(HERE.plays[0].key), HERE.plays[0].on)
        self.assertEqual([cue.name for cue in kept.cues], ["Victory"])

    def test_only_one_step_is_asked_for_and_only_while_it_is_needed(self) -> None:
        asked: list[Any] = []
        self.rules.set_up_requested.connect(asked.append)
        status = needs("Minecraft", "missing")
        self.rules.set_found([], [status])
        row = self.open("Minecraft")
        self.assertEqual(row.head._state, "Not set up yet")
        button = next(each for each in row.body.findChildren(QtWidgets.QPushButton) if each.text() == "Set up")
        QTest.mouseClick(button, LEFT)
        self.assertEqual(asked, [status])
        self.rules.set_found([], [needs("Minecraft", "installed")])
        self.assertEqual(row.head._state, "")
        self.assertNotIn("Set up", [each.text() for each in row.body.findChildren(QtWidgets.QPushButton)])

    def test_a_game_that_needs_the_players_name_says_so(self) -> None:
        profile = next(each for each in games_live.PROFILES if each.needs_name and each.here())
        row = self.open(profile.name)
        self.assertEqual(row.head._state, "Needs your name")
        QTest.keyClicks(row.body.findChild(QtWidgets.QLineEdit), "Sam")
        self.assertEqual(row.head._state, "")
        self.assertEqual(settings_for(self.stored(), profile.name).player_name, "Sam")

    def test_games_for_other_systems_can_be_read_but_not_switched(self) -> None:
        with mock.patch.object(games_live.sys, "platform", "linux"):
            row = self.open("Rainbow Six Siege")
            self.assertEqual(row.head._state, "Only on Windows")
            self.assertTrue(row.head.switch.isHidden())
            self.assertIsNotNone(row.ticks)

    # -------------------------------------------------------------- plays the player showed Clipz

    def test_cues_are_added_changed_switched_off_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(screen, "data_dir", lambda: Path(folder)):
            picture = screen.cues_folder() / "kill.png"
            picture.parent.mkdir()
            image = QtGui.QImage(60, 20, QtGui.QImage.Format.Format_RGB32)
            image.fill(QtGui.QColor("red"))
            image.save(str(picture))
            asked: list[Any] = []
            self.rules.teach_requested.connect(lambda game, cue: asked.append((game, cue)))
            row = self.open("ELDEN RING")
            teach = next(each for each in row.body.findChildren(QtWidgets.QPushButton) if each.text() == "Show a play")
            QTest.mouseClick(teach, LEFT)
            self.assertEqual(asked, [("ELDEN RING", None)])

            first = Cue("Enemy felled", picture.name, (0.3, 0.4, 0.4, 0.1), 0.5)
            row.add_cue(first)
            self.assertEqual(row.head._summary, "“Enemy felled”")
            again = settings_for(self.stored(), "ELDEN RING").cues
            self.assertEqual(again, [first])

            line = row.body.findChild(game_rules._CueRow)
            self.assertFalse(line.findChild(QtWidgets.QLabel).pixmap().isNull())
            change = next(each for each in line.findChildren(QtWidgets.QPushButton) if each.text() == "Change")
            QTest.mouseClick(change, LEFT)
            self.assertEqual(asked[-1], ("ELDEN RING", first))
            second = Cue("Great enemy felled", picture.name, (0.3, 0.4, 0.4, 0.1), 0.7)
            row.add_cue(second, replaces=first)
            self.assertEqual([cue.name for cue in row.settings.cues], ["Great enemy felled"])

            line = row.body.findChildren(game_rules._CueRow)[-1]
            QTest.mouseClick(line.findChild(game_rules.ToggleSwitch), LEFT)
            self.assertFalse(settings_for(self.stored(), "ELDEN RING").cues[0].on)
            remove = next(each for each in line.findChildren(QtWidgets.QPushButton) if each.text() == "Remove")
            QTest.mouseClick(remove, LEFT)
            QTest.qWait(20)
            self.assertEqual(settings_for(self.stored(), "ELDEN RING").cues, [])
            self.assertTrue(picture.exists())  # undoing must be able to bring it back

            cfg = copy.deepcopy(DEFAULT_CONFIG)
            games_live.store_settings(cfg, games_live.GameSettings("skate.", cues=[first]))
            screen.forget_unused(cfg)
            self.assertTrue(picture.exists())
            screen.forget_unused(DEFAULT_CONFIG)
            self.assertFalse(picture.exists())

    # -------------------------------------------------------------- in the settings

    def test_the_settings_page_saves_and_undoes_the_rules(self) -> None:
        page = SettingsPage(self.art)
        self.addCleanup(page.deleteLater)
        page.load(self.cfg)
        page.show_game(HERE.name)
        QTest.qWait(10)
        row = page.rules.row(HERE.name)
        QTest.mouseClick(row.ticks.ticks[HERE.plays[0].key], LEFT)
        self.assertTrue(page.is_dirty())
        self.assertIn(HERE.name, page.collect()["autoclip"]["games"])
        page.load(self.cfg)
        self.assertFalse(page.is_dirty())
        self.assertEqual(page.collect()["autoclip"]["games"], {})

    def test_the_focus_goes_along_to_the_section_that_opens(self) -> None:
        page = SettingsPage(self.art)
        self.addCleanup(page.deleteLater)
        page.show()
        names = {button.text(): button for button in page._nav_group.buttons()}
        names["General"].setFocus()
        page.show_section("autoclip")
        self.assertIs(page.window().focusWidget(), names["Auto-clipping"])


class WordsTest(unittest.TestCase):
    def test_what_is_caught_in_words(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        settings = settings_for(cfg, "Counter-Strike 2")
        for key in settings.plays:
            settings.plays[key] = key == "zeus"
        self.assertEqual(in_words(settings), "Zeus kills")
        settings.plays["quad"] = True
        self.assertEqual(in_words(settings), "Quad kills and Zeus kills")  # a name keeps its capital
        settings.cues = [Cue("Victory", "", (0, 0, 1, 1)), Cue("Defeat", "", (0, 0, 1, 1), 0.5, False)]
        self.assertEqual(in_words(settings), "Quad kills, Zeus kills and “Victory”")
        settings.enabled = False
        self.assertEqual(in_words(settings), "Off")

    def test_the_status_names_the_game_and_what_it_waits_for(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)

        def status(game: str = "", source: dict[str, Any] | None = None, **engine: Any) -> dict[str, Any]:
            return {"game": {"name": game, "app_id": "", "since": 0.0} if game else None, "autoclip": {"source": source, **engine}}

        self.assertEqual(describe_autoclip(None, cfg)[0], "Paused")
        self.assertEqual(describe_autoclip(status(), cfg)[::2], ("On", "ok"))
        heard = {"game": "Minecraft", "heard_at": time.time(), "problem": ""}
        title, words, kind = describe_autoclip(status("Minecraft", heard), cfg)
        self.assertEqual((title, kind), ("On in Minecraft", "ok"))
        self.assertTrue(words.startswith("Catching "), words)
        silent = {"game": "Minecraft", "heard_at": None, "problem": ""}
        self.assertEqual(describe_autoclip(status("Minecraft", silent), cfg)[::2], ("Waiting for Minecraft", "warn"))
        broken = {"game": "Minecraft", "heard_at": None, "problem": "The log can't be read."}
        self.assertEqual(describe_autoclip(status("Minecraft", broken), cfg), ("Needs attention", "The log can't be read.", "error"))
        self.assertEqual(describe_autoclip(status("ELDEN RING"), cfg)[::2], ("Nothing chosen for ELDEN RING", "warn"))
        cfg["autoclip"]["games"] = {"Minecraft": {"enabled": False}}
        self.assertEqual(describe_autoclip(status("Minecraft", heard), cfg)[::2], ("Off in Minecraft", "off"))
        last = {"label": "Quad Kill", "timestamp": time.time() - 5}
        self.assertIn("quad kill", describe_autoclip(status(last_event=last), cfg)[1])
        cfg["autoclip"]["enabled"] = False
        self.assertEqual(describe_autoclip(status(), cfg)[0], "Off")


if __name__ == "__main__":
    unittest.main()
