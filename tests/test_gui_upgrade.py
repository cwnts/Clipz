"""The 4.0 window: the command palette, the quiet mode next to a game, and the new buttons of every page."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from clipz import catalog, overlay
from clipz.config import load_config, runtime_dir, save_config
from clipz.db import ClipDatabase
from clipz.edit import Edit

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6 import QtCore, QtGui, QtMultimedia, QtWidgets
    from PyQt6.QtTest import QTest

    from clipz.ui import editor_page, palette
    from clipz.ui.exporting import reel_of
    from clipz.ui.preview import PreviewPlayer
    from clipz.ui.status import describe_eco, describe_engine, describe_recorder, describe_sound
except ImportError as exc:
    raise unittest.SkipTest(f"PyQt6 unavailable: {exc}") from exc

Qt = QtCore.Qt
LEFT, NONE, CTRL = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier
SECONDS = 8.0
PLAYING = {"pid": 1, "recorder": {"state": "recording"}, "game": {"name": "Counter-Strike 2"}}
IDLE = {"pid": 1, "recorder": {"state": "recording"}, "game": None}
# (game, trigger, seconds ago, favorite, watched, plays)
CLIPS = (
    ("Counter-Strike 2", "Ace", 60, False, False, [(2.0, "Kill"), (3.0, "Ace")]),
    ("Counter-Strike 2", "TripleKill", 300, True, True, [(4.0, "TripleKill")]),
    ("Counter-Strike 2", "Manual", 500, False, True, []),
    ("Minecraft", "Manual", 3 * 86400, False, False, []),
)


def application() -> QtWidgets.QApplication:
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert isinstance(app, QtWidgets.QApplication)
    return app


# Kept for the whole run: when a test drops the last reference, Qt makes a new application for the next one, and after
# a few of those no animation in this process ever moves again.
_APP = application()


def wait_for(found: Callable[[], Any], seconds: float = 20.0) -> bool:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if found():
            return True
        QTest.qWait(20)
    return bool(found())


def sample(path: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=30:duration={SECONDS}",
         "-f", "lavfi", "-i", f"sine=440:duration={SECONDS}", "-c:v", "libx264", "-preset", "ultrafast", "-g", "30",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
        check=True, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    return path


def command(title: str, group: str = "Actions", words: str = "") -> palette.Command:
    return palette.Command(group, title, "play", lambda: None, words=words)


class FindingCommands(unittest.TestCase):
    def setUp(self) -> None:
        self.all = [
            command("Save clip"),
            command("Take screenshot", words="picture"),
            command("Open clips folder"),
            command("Turn on Game-only Eco", words="gpu"),
            command("Counter-Strike 2", "Games"),
        ]

    def titles(self, query: str) -> list[str]:
        return [found.title for found in palette.matching(query, self.all)]

    def test_nothing_typed_keeps_everything_in_order(self) -> None:
        self.assertEqual(self.titles(""), [each.title for each in self.all])

    def test_the_closest_comes_first(self) -> None:
        self.assertEqual(self.titles("clip"), ["Save clip", "Open clips folder"])
        self.assertEqual(self.titles("o")[0], "Open clips folder")
        self.assertEqual(self.titles("STRIKE"), ["Counter-Strike 2"])

    def test_every_word_has_to_fit(self) -> None:
        self.assertEqual(self.titles("clip save"), ["Save clip"])
        self.assertEqual(self.titles("save folder"), [])

    def test_other_words_and_single_letters_find_it_too(self) -> None:
        self.assertEqual(self.titles("gpu"), ["Turn on Game-only Eco"])
        self.assertEqual(self.titles("games"), ["Counter-Strike 2"])
        self.assertEqual(self.titles("scrnsht"), ["Take screenshot"])
        self.assertEqual(self.titles("xyz"), [])


class StatusWords(unittest.TestCase):
    def test_the_graphics_card_is_named_when_the_recorder_tells(self) -> None:
        cfg = {"recorder": {"replay_seconds": 60, "fps": 60}}
        status = {"recorder": {"state": "recording", "eco_mode": "eco"}, "gpu": {"name": "RTX 4070"}}
        self.assertIn("GPU Eco mode, RTX 4070", describe_recorder(status, cfg)[1])
        self.assertIn("Radeon", describe_recorder({"recorder": {"state": "recording"}, "gpu": "Radeon"}, cfg)[1])
        plain = describe_recorder({"recorder": {"state": "recording"}}, cfg)[1]
        self.assertEqual(plain, "Keeping the last 60 seconds, 60 frames per second.")

    def test_sound_eco_and_engine(self) -> None:
        both = {"recorder": {"audio_tracks": ["default_output", "default_input"]}}
        on = {"recorder": {"state": "recording"}}
        self.assertEqual(describe_sound({}, both)[0], "Ready", "the recorder is off")
        silent = {"recorder": {"state": "recording", "sound": [], "warning": "No sound."}}
        self.assertEqual(describe_sound(silent, both), ("No sound", "No sound.", "warn"))
        self.assertEqual(describe_sound(on, both), ("Recording", "Game sound and your microphone, on separate tracks.", "ok"))
        self.assertEqual(describe_sound(None, {"recorder": {"audio_tracks": ["default_output"]}}), ("Ready", "Game sound only.", "off"))
        self.assertEqual(describe_sound({}, {})[2], "warn")
        self.assertEqual((describe_eco(True)[2], describe_eco(False)[2]), ("ok", "off"))
        self.assertEqual(describe_engine("/usr/bin/ffmpeg", "")[2], "ok")
        self.assertEqual(describe_engine("", "")[2], "error")
        self.assertEqual(describe_engine("/usr/bin/ffmpeg", "No recorder was found."), ("Incomplete", "No recorder was found.", "error"))


class PreviewFrames(unittest.TestCase):
    def setUp(self) -> None:
        self.app = application()

    def shown(self, player: PreviewPlayer, width: int, height: int) -> tuple[int, int]:
        image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.darkGreen)
        frame = mock.Mock()
        frame.isValid.return_value, frame.toImage.return_value = True, image
        seen: list[QtGui.QImage] = []
        player.frame.connect(seen.append)
        player._wanted, player._last_frame = True, 0.0
        player._on_frame(frame)
        player.frame.disconnect(seen.append)
        return seen[0].width(), seen[0].height()

    def test_a_picture_is_shrunk_once_and_keeps_its_shape(self) -> None:
        player = PreviewPlayer()
        self.assertEqual(self.shown(player, 3840, 2160), (640, 360))
        self.assertEqual(self.shown(player, 800, 450), (640, 360))
        self.assertEqual(self.shown(player, 1080, 1920), (202, 360))
        self.assertEqual(self.shown(player, 320, 180), (320, 180))  # never larger
        self.assertEqual(self.shown(PreviewPlayer(max_size=(960, 540)), 3840, 2160), (960, 540))
        self.assertEqual(self.shown(PreviewPlayer(max_size=None), 2560, 1440), (2560, 1440))

    def test_no_more_than_24_pictures_a_second_are_converted(self) -> None:
        player, frame = PreviewPlayer(), mock.Mock()
        frame.isValid.return_value = True
        frame.toImage.return_value = QtGui.QImage(64, 36, QtGui.QImage.Format.Format_RGB32)
        player._wanted = True
        with mock.patch("clipz.ui.preview.time.monotonic") as clock:
            for number in range(120):  # two seconds at 60 a second
                clock.return_value = 100.0 + number / 60
                player._on_frame(frame)
        self.assertLessEqual(frame.toImage.call_count, 50)
        self.assertGreaterEqual(frame.toImage.call_count, 46)

    def test_stopping_lets_go_of_the_file_and_the_last_picture(self) -> None:
        with tempfile.TemporaryDirectory(prefix="clipz_preview_") as folder:
            player = PreviewPlayer()
            seen: list[QtGui.QImage] = []
            player.frame.connect(seen.append)
            self.assertTrue(player.play(str(sample(Path(folder) / "clip.mp4"))))
            self.assertTrue(wait_for(lambda: seen), "no picture arrived")
            self.assertEqual((seen[0].width(), seen[0].height()), (640, 360))
            player.stop()
            QTest.qWait(50)
            self.assertTrue(player._player.source().isEmpty())
            self.assertFalse(player._sink.videoFrame().isValid())
            self.assertFalse(player.is_playing())


class FindingTheAction(unittest.TestCase):
    def find(self, detect: Any) -> list[float]:
        with (
            mock.patch.object(editor_page.clipz_tools, "detect_action_moments", detect),
            mock.patch.object(editor_page.clipz_tools, "pick_still_time", return_value=4.8) as pick,
        ):
            found = editor_page.find_action(Path("clip.mp4"), 8.0)
            if not pick.called:
                return found
            pick.assert_called_once_with(Path("clip.mp4"), 8.0, 8.0 * 0.6, None)
            return found

    def test_moments_come_without_their_label(self) -> None:
        self.assertEqual(self.find(lambda _path, cancel: [(2.5, "ActionPeak"), (7.0, "ActionPeak")]), [2.5, 7.0])

    def test_the_best_picture_is_the_way_out(self) -> None:
        self.assertEqual(self.find(lambda _path, cancel: []), [4.8])


@unittest.skipIf(sys.platform == "win32", "Windows has no such signals")
class Signals(unittest.TestCase):
    def test_a_signal_quits_without_any_timer(self) -> None:
        code = (
            "import os, signal, sys\n"
            "from PyQt6 import QtCore\n"
            "from clipz.gui import _quit_on_signals\n"
            "app = QtCore.QCoreApplication([])\n"
            "_quit_on_signals(app, lambda: app.exit(7))\n"
            "assert not app.findChildren(QtCore.QTimer)\n"
            "print('ready', flush=True)\n"
            "sys.exit(app.exec())\n"
        )
        root = Path(__file__).resolve().parents[1]
        running = subprocess.Popen([sys.executable, "-c", code], cwd=root, stdout=subprocess.PIPE, text=True)
        try:
            assert running.stdout is not None
            self.assertEqual(running.stdout.readline().strip(), "ready")
            time.sleep(0.3)  # the event loop is asleep by now
            running.send_signal(signal.SIGTERM)
            self.assertEqual(running.wait(timeout=10), 7)
        finally:
            running.kill()
            running.communicate()


@unittest.skipUnless(sys.platform.startswith("linux"), "only Linux has PipeWire")
class AudioBackend(unittest.TestCase):
    def test_pulseaudio_is_chosen_before_qt_loads_when_pipewire_is_not_running(self) -> None:
        with tempfile.TemporaryDirectory(prefix="clipz_audio_") as empty:
            env = {**os.environ, "XDG_RUNTIME_DIR": empty, "PIPEWIRE_RUNTIME_DIR": empty, "QT_QPA_PLATFORM": "offscreen"}
            env.pop("QT_AUDIO_BACKEND", None)
            code = "import os, clipz.ui.media; print(os.environ.get('QT_AUDIO_BACKEND'))"
            root = Path(__file__).resolve().parents[1]
            out = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "pulseaudio", out.stderr)


class WindowTest(unittest.TestCase):
    """The real window with real files, in folders of its own. One window for all tests; setUp brings it back home."""

    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory(prefix="clipz_gui_", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        names = ("CONFIG_HOME", "DATA_HOME", "CACHE_HOME", "RUNTIME_DIR")
        environment = mock.patch.dict(os.environ, {f"XDG_{name}": str(root / name.lower()) for name in names})
        environment.start()
        cls.addClassCleanup(environment.stop)
        for name in ("CLIPZ_CONFIG", "CACHYCLIP_CONFIG", "DBUS_SESSION_BUS_ADDRESS"):
            os.environ.pop(name, None)

        from clipz.gui import _apply_palette
        from clipz.theme import build_stylesheet
        from clipz.ui.assets import ensure_assets
        from clipz.ui.window import ClipzWindow

        cfg = load_config()
        cfg["general"].update(autostart_replay=False, clips_dir=str(root / "clips"))
        cfg["autoclip"]["auto_install_game_configs"] = False
        cfg["shortcuts"]["global_enabled"] = False
        save_config(cfg)
        recording, now = sample(root / "recording.mp4"), time.time()
        cls.db = ClipDatabase()
        for game, trigger, age, favorite, watched, marks in CLIPS:
            stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(now - age))
            path = root / "clips" / f"{game.replace(' ', '-')}_{trigger}_{stamp}.mp4"
            path.parent.mkdir(exist_ok=True)
            shutil.copyfile(recording, path)
            clip_id = cls.db.add_clip(
                path, game, trigger, duration_sec=SECONDS, size_bytes=path.stat().st_size, width=1280, height=720, fps=30.0,
                audio_tracks=1, created_at=now - age, marks=marks, viewed_at=now if watched else 0.0,
            )  # fmt: skip
            if favorite:
                cls.db.update_clip(int(clip_id), favorite=True)
        cls.app = application()
        cls.app.setStyle("Fusion")
        _apply_palette(cls.app, QtGui)
        cls.app.setStyleSheet(build_stylesheet(ensure_assets()))
        QtCore.QStandardPaths.setTestModeEnabled(True)
        QtCore.QSettings.setPath(QtCore.QSettings.Format.NativeFormat, QtCore.QSettings.Scope.UserScope, str(root / "config"))
        cls.window = ClipzWindow(QtGui.QIcon())
        cls.addClassCleanup(cls._quit)
        cls.window.resize(1360, 860)

    @classmethod
    def _quit(cls) -> None:
        with mock.patch.object(QtWidgets.QApplication, "quit"):
            cls.window._quit_app()
        cls.window.deleteLater()
        QTest.qWait(20)

    def setUp(self) -> None:
        window = self.window
        window.show()
        window.activateWindow()
        self.assertTrue(wait_for(window.isActiveWindow))
        window.commands.dismiss()
        window.shell.status_panel.dismiss()
        window._go("home")
        self.status: dict[str, Any] | None = None
        reading = mock.patch("clipz.ui.window.daemon.read_status", lambda: self.status)
        reading.start()
        self.addCleanup(reading.stop)
        window._tick()

    def set_status(self, status: dict[str, Any] | None) -> None:
        self.status = status
        self.window._tick()

    @contextlib.contextmanager
    def elsewhere(self) -> Any:
        """Another window has the focus, such as the game."""
        with mock.patch.object(self.window, "isActiveWindow", return_value=False):
            self.window._sync_live()
            yield
        self.window._sync_live()

    # ------------------------------------------------------------------ the command palette

    def open_palette(self, query: str = "") -> list[str]:
        QTest.keyClick(self.window, Qt.Key.Key_K, CTRL)
        self.assertTrue(self.window.commands.isVisible())
        QTest.keyClicks(self.window.commands.search, query)
        return [found.title for found in self.window.commands.shown()]

    def test_ctrl_k_offers_everything(self) -> None:
        titles = self.open_palette()
        for wanted in (
            "Save clip", "Save last 30 seconds", "Take screenshot", "Start recording", "Add bookmark", "Turn on the replay buffer",
            "Turn on Game-only Eco", "Open clips folder", "Run diagnostics", "Home", "All clips", "Favorites", "Highlights",
            "Unwatched clips", "General settings", "Recording settings", "Library settings", "Auto-clipping settings",
            "Overlay settings", "Hotkeys settings", "Diagnostics", "Counter-Strike 2", "Minecraft", "Ace",
        ):  # fmt: skip
            self.assertIn(wanted, titles)
        self.assertTrue(self.window.commands.search.hasFocus())
        self.assertFalse(self.window.commands.grab().isNull())
        QTest.keyClick(self.window.commands.search, Qt.Key.Key_K, CTRL)
        self.assertFalse(self.window.commands.isVisible())

    def test_esc_and_a_click_next_to_it_close_only_the_palette(self) -> None:
        self.window._go("favorites")
        self.open_palette("save")
        QTest.keyClick(self.window.commands.search, Qt.Key.Key_Escape)
        self.assertFalse(self.window.commands.isVisible())
        self.assertEqual(self.window.library_page.place, "favorites")
        self.open_palette()
        QTest.mouseClick(self.window.commands, LEFT, NONE, self.window.commands.box.geometry().center())
        self.assertTrue(self.window.commands.isVisible())
        QTest.mouseClick(self.window.commands, LEFT, NONE, QtCore.QPoint(5, 5))
        self.assertFalse(self.window.commands.isVisible())

    def test_enter_runs_what_is_chosen(self) -> None:
        window = self.window
        self.assertEqual(self.open_palette("minec")[0], "Minecraft")
        QTest.keyClick(window.commands.search, Qt.Key.Key_Return)
        self.assertEqual(window.library_page.place, "game:Minecraft")

        self.open_palette("hotkeys sett")
        QTest.keyClick(window.commands.search, Qt.Key.Key_Return)
        self.assertEqual((window.stack.currentWidget(), window.settings_page._stack.currentIndex()), (window.settings_page, 5))

        with mock.patch.object(window, "_save_clip") as save:
            self.assertEqual(self.open_palette("save")[:2], ["Save clip", "Save last 30 seconds"])
            QTest.keyClick(window.commands.search, Qt.Key.Key_Down)
            QTest.keyClick(window.commands.search, Qt.Key.Key_Return)
        save.assert_called_once_with(30)

        self.open_palette("unwatched")
        QTest.keyClick(window.commands.search, Qt.Key.Key_Return)
        self.assertEqual(window.library_page.place, "search")
        self.assertEqual(window.shell.strip.search.text(), "unwatched")

    def test_a_clip_opens_in_the_editor_and_the_palette_stays_on_top_there(self) -> None:
        window = self.window
        self.open_palette("triple")
        QTest.keyClick(window.commands.search, Qt.Key.Key_Return)
        page = window.editor_page
        self.assertIs(window.stack.currentWidget(), page)
        self.assertEqual(catalog.title_of(page._clip), "Triple kill")
        self.assertIs(page.screen.currentWidget(), page.video)
        self.open_palette("nothing like this")
        self.assertTrue(window.commands.nothing.isVisible())
        self.assertIs(page.screen.currentWidget(), page.canvas)  # the video's own surface would cover the palette
        window.commands.dismiss()
        self.assertIs(page.screen.currentWidget(), page.video)

    def test_changing_pages_quickly(self) -> None:
        """A page that fades in again before it was done used to end the whole program."""
        for page in (2, 3, 2, 3, 0, 2):
            self.window._show_page(page)
            QTest.qWait(15)
        self.assertTrue(wait_for(lambda: self.window.settings_page.graphicsEffect() is None, 5))

    # ------------------------------------------------------------------ next to a running game

    def test_a_running_game_gets_the_whole_graphics_card(self) -> None:
        window, page = self.window, self.window.library_page
        feature = page.home.last.feature
        self.set_status(PLAYING)
        self.assertTrue(page._live)  # the player is looking at Clipz
        feature.player.play(str(self.db.list_clips(limit=1)[0]["filepath"]))
        self.assertFalse(feature.player._player.source().isEmpty())
        with self.elsewhere():
            self.assertFalse(page._live)
            self.assertTrue(feature.player._player.source().isEmpty())
            self.assertFalse(window.art._active)
        self.assertTrue(page._live)
        self.assertTrue(window.art._active)

    def test_the_game_may_start_while_another_window_is_in_front(self) -> None:
        window = self.window
        self.set_status(IDLE)
        with self.elsewhere():
            self.assertTrue(window.art._active)  # no game: new covers may still be made
            self.set_status(PLAYING)
            self.assertFalse(window.art._active)
            self.set_status(IDLE)
            self.assertTrue(window.art._active)

    def test_a_hidden_window_looks_less_often(self) -> None:
        window = self.window
        self.assertEqual(window._tick_timer.interval(), 2000)
        window.hide()
        self.assertEqual(window._tick_timer.interval(), 6000)
        window._expect_clip()  # but not while a clip that was asked for is on its way
        self.assertEqual(window._tick_timer.interval(), 2000)
        window._clip_due = 0.0
        window._tick()
        self.assertEqual(window._tick_timer.interval(), 6000)
        window.show()
        self.assertEqual(window._tick_timer.interval(), 2000)

    def test_the_recorders_news_arrive_without_asking(self) -> None:
        window = self.window
        self.assertEqual(window._watcher.directories(), [str(runtime_dir())])
        self.assertFalse(window._overlay_timer.isActive())
        with mock.patch.object(window.overlay, "show_auto_clip_event") as show:
            overlay.write_auto_clip_event("Counter-Strike 2", "Ace")
            self.assertTrue(wait_for(lambda: show.called, 5))
        show.assert_called_once_with("Counter-Strike 2", "Ace")

    def test_the_library_is_only_read_again_when_it_changed(self) -> None:
        window = self.window
        with mock.patch.object(window.db, "list_clips", wraps=window.db.list_clips) as read:
            for _ in range(5):
                window._tick()
            read.assert_not_called()
            window._fingerprint = (0, 0, 0)
            window._tick()
            read.assert_called_once()

    # ------------------------------------------------------------------ Game-only Eco

    def test_game_only_eco_is_one_click(self) -> None:
        window, panel = self.window, self.window.shell.status_panel
        window._toggle_status_panel()
        self.assertFalse(panel.eco_switch.isChecked())
        with mock.patch.object(window, "_restart_daemon") as restart:
            QTest.mouseClick(panel.eco_switch, LEFT)
            self.assertTrue(load_config()["recorder"]["only_record_when_gaming"])
            self.assertTrue(window.settings_page.s_eco.isChecked())
            self.assertFalse(window.settings_page.is_dirty())
            self.assertIn("on", panel.eco.headline.text())
            restart.assert_not_called()  # nothing runs
            self.set_status(IDLE)
            QTest.mouseClick(panel.eco_switch, LEFT)
            self.assertFalse(load_config()["recorder"]["only_record_when_gaming"])
            restart.assert_called_once_with()

    def test_eco_goes_back_when_it_can_not_be_saved(self) -> None:
        window, panel = self.window, self.window.shell.status_panel
        with mock.patch("clipz.ui.window.save_config", side_effect=OSError("full")), mock.patch.object(window, "_warn") as warn:
            window._set_eco(True)
        warn.assert_called_once()
        self.assertFalse(window.cfg["recorder"]["only_record_when_gaming"])
        self.assertFalse(panel.eco_switch.isChecked())

    def test_eco_leaves_unsaved_settings_alone(self) -> None:
        window, settings = self.window, self.window.settings_page
        settings.s_audio_mic.setChecked(not settings.s_audio_mic.isChecked())
        wanted = settings.s_audio_mic.isChecked()
        window._set_eco(True)
        self.assertEqual((settings.s_audio_mic.isChecked(), settings.s_eco.isChecked(), settings.is_dirty()), (wanted, True, True))
        settings.load(window.cfg)
        window._set_eco(False)

    # ------------------------------------------------------------------ cards, search and the reel

    def test_trim_on_a_card_opens_the_clip_ready_to_cut(self) -> None:
        window = self.window
        window._go("clips")
        QTest.qWait(50)
        grid = window.library_page.browse.grid
        row = next(number for number, entry in enumerate(grid.model_.rows) if isinstance(entry, dict))  # below the heading
        cell = grid.visualRect(grid.model_.index(row))
        spot = grid.delegate.tools(cell)["trim"].center()
        self.assertEqual(grid.delegate.zone(cell, spot), "trim")
        QTest.mouseMove(grid.viewport(), spot)
        self.assertFalse(grid.grab().isNull())
        QTest.mouseClick(grid.viewport(), LEFT, NONE, spot)
        self.assertIs(window.stack.currentWidget(), window.editor_page)
        self.assertEqual(window.editor_page.tool(), "cut")
        self.assertFalse(window.editor_page.is_playing())

    def found(self) -> int:
        return sum(isinstance(entry, dict) for entry in self.window.library_page.browse.grid.model_.rows)

    def test_words_that_narrow_a_search(self) -> None:
        window, page = self.window, self.window.library_page
        for words, clips in (("gold", 1), ("favorites", 1), ("unwatched minecraft", 1), ("gold minecraft", 0)):
            window.shell.strip.search_for(words)
            self.assertEqual(page.place, "search")
            self.assertEqual(self.found(), clips, words)
        window.shell.strip.search_for("counter")
        header = page.browse.header
        QTest.mouseClick(header.tokens["gold"], LEFT)
        self.assertEqual(window.shell.strip.search.text(), "counter gold")
        self.assertEqual(self.found(), 1)
        QTest.mouseClick(header.tokens["gold"], LEFT)
        self.assertEqual(window.shell.strip.search.text(), "counter")

    def test_a_reel_is_made_from_the_plays_of_a_session(self) -> None:
        clips = self.window.library_page.library.of_game("Counter-Strike 2")
        reel = reel_of(clips)
        self.assertEqual([Path(part.path).name.split("_")[1] for part in reel.parts], ["TripleKill", "Ace"])  # the oldest first
        self.assertEqual([(part.start, part.end) for part in reel.parts], [(0.0, 6.5), (0.0, 5.5)])
        missing = [{**clip, "filepath": "/nowhere.mp4"} for clip in clips]
        self.assertEqual(reel_of(missing).parts[0].path, "")

    def test_the_reel_button_makes_a_new_clip(self) -> None:
        window, last = self.window, self.window.library_page.home.last
        self.assertTrue(last.reel.isVisibleTo(last))
        QTest.mouseClick(last.reel, LEFT)
        self.assertIsNotNone(window._export_job)
        self.assertTrue(wait_for(lambda: window._export_job is None, 90))
        made = window.db.list_clips(limit=1)[0]
        self.addCleanup(window._reload_library)
        self.addCleanup(window.db.delete_clip, int(made["id"]))
        self.assertEqual(catalog.title_of(made), "Counter-Strike 2 highlight reel")
        self.assertAlmostEqual(float(made["duration_sec"]), 12.0, delta=0.4)
        self.assertEqual(int(window.editor_page._clip["id"]), int(made["id"]))

    # ------------------------------------------------------------------ the editor

    def edit_clip(self, trigger: str) -> Any:
        clip = next(clip for clip in self.db.list_clips(limit=9) if clip["trigger_type"] == trigger)
        self.window._edit(clip)
        desk = self.window.editor_page.desk
        self.addCleanup(desk.change, lambda edit: edit.restore_all())
        return desk

    def test_smart_trim_keeps_the_known_plays(self) -> None:
        desk = self.edit_clip("TripleKill")
        QTest.mouseClick(self.window.editor_page.cut_panel.smart, LEFT)
        self.assertEqual([(part.start, part.end) for part in desk.edit.parts], [(0.0, 6.5)])

    def test_smart_trim_finds_the_action_in_a_clip_without_marks(self) -> None:
        desk, panel = self.edit_clip("Manual"), self.window.editor_page.cut_panel
        self.assertEqual(desk.moments, [])
        with mock.patch.object(editor_page, "find_action", return_value=[5.0]) as find:
            QTest.mouseClick(panel.smart, LEFT)
            self.assertFalse(panel.smart.isEnabled())
            self.assertTrue(wait_for(panel.smart.isEnabled))
        self.assertEqual(find.call_args.args[:2], (Path(str(self.window.editor_page._clip["filepath"])), SECONDS))
        self.assertEqual([(part.start, part.end) for part in desk.edit.parts], [(1.0, 7.5)])
        desk.undo()
        self.assertTrue(desk.edit.untouched())

    def test_smart_trim_works_on_a_real_file_without_any_help(self) -> None:
        desk, panel = self.edit_clip("Manual"), self.window.editor_page.cut_panel
        with mock.patch.object(editor_page.clipz_tools, "detect_action_moments", return_value=[]):
            QTest.mouseClick(panel.smart, LEFT)
            self.assertTrue(wait_for(panel.smart.isEnabled, 60))
        self.assertLess(desk.edit.length(), SECONDS)

    def test_a_cut_made_by_hand_during_the_search_stays(self) -> None:
        desk, panel = self.edit_clip("Manual"), self.window.editor_page.cut_panel
        go_on = threading.Event()
        with mock.patch.object(editor_page, "find_action", side_effect=lambda *_: go_on.wait(10) and [5.0]):
            QTest.mouseClick(panel.smart, LEFT)
            desk.change(lambda edit: edit.keep_only([2.0], before=1.0, after=1.0))
            go_on.set()
            self.assertTrue(wait_for(panel.smart.isEnabled))
        self.assertEqual([(part.start, part.end) for part in desk.edit.parts], [(1.0, 3.0)])

    def test_the_action_of_another_clip_is_ignored(self) -> None:
        desk = self.edit_clip("Manual")
        self.window.editor_page._on_action("/some/other/clip.mp4", [5.0])
        self.assertTrue(desk.edit.untouched())

    # ------------------------------------------------------------------ settings and diagnostics

    def test_gpu_eco_mode_can_be_chosen(self) -> None:
        settings, cfg = self.window.settings_page, load_config()
        cfg["recorder"].pop("gpu_eco_mode", None)
        choice = next(each.widget for each in settings._bindings if each.key == "gpu_eco_mode")
        settings.load(cfg)
        self.addCleanup(settings.load, self.window.cfg)
        self.assertEqual(choice.value(), "auto")
        choice.set_value("eco")
        self.assertEqual(settings.collect()["recorder"]["gpu_eco_mode"], "eco")
        settings.load({**cfg, "recorder": {**cfg["recorder"], "gpu_eco_mode": "quality"}})
        self.assertEqual(choice.value(), "quality")

    def test_lists_leave_no_empty_rows(self) -> None:
        from clipz import catalog

        window, page = self.window, self.window.library_page
        header, grid = page.browse.header, page.browse.grid
        window._go("clips")
        self.assertTrue(header.headed)
        self.assertGreater(header.game.y(), 60)
        window._go("favorites")
        self.assertFalse(header.headed)
        self.assertLess(header.game.y(), 60)  # beside the title
        grid.doItemsLayout()
        first = grid.visualRect(grid.model_.index(1))
        self.assertGreater(first.top(), header.sort.geometry().bottom() + 8)
        self.assertIs(header.game.nextInFocusChain(), header.sort)
        window.shell.strip.search_for("W" * 100)
        heading = page.browse._empty.findChild(QtWidgets.QLabel, "cardTitle")
        self.assertLessEqual(heading.width(), page.width())
        self.assertIn("W" * 100, heading.toolTip())
        window._go("home")
        last = page.home.last
        game = catalog.game_of(last._session.clips[0])
        others = [clip for clip in last._older if catalog.game_of(clip) != game]
        self.assertTrue(others)
        self.assertEqual(last._older[-len(others) :], others)  # this game's own clips come first
        self.assertTrue(last._when_before(others[0]).startswith(catalog.game_of(others[0]) + ", "))
        self.assertNotIn(game, last._when_before(last._session.clips[0]))

    def test_best_plays_look_past_the_favorites(self) -> None:
        from clipz import catalog

        clips = [
            {"id": n, "game": "Counter-Strike 2", "trigger_type": "Ace" if n < 30 else "TripleKill", "created_at": 1e9 + n, "favorite": n < 30}
            for n in range(33)
        ]
        shelves = {shelf.key: shelf.clips for shelf in catalog.Library(clips).shelves()}
        self.assertEqual({clip["id"] for clip in shelves["best"]}, {30, 31, 32})

    def test_diagnostics_at_a_glance(self) -> None:
        window, page = self.window, self.window.diagnostics_page
        window._show_page(3)
        self.assertTrue(wait_for(page.rerun.isEnabled, 60))
        self.set_status({**PLAYING, "gpu": "RTX 4070"})
        self.assertEqual(list(page.cards), ["replay", "sound", "hotkeys", "engine"])
        said = {key: card.accessibleName() for key, card in page.cards.items()}
        self.assertTrue(said["replay"].startswith("Replay and GPU: Ready"))
        self.assertIn("RTX 4070", said["replay"])
        self.assertTrue(said["sound"].startswith("Sound and mic: "))
        self.assertTrue(said["hotkeys"].startswith("Hotkeys in games: Only in Clipz"))
        self.assertTrue(said["engine"].startswith("Recorder and editor: "))
        self.assertNotIn("Checking", said["engine"])
        self.assertIn("Background engine", page.report.toPlainText())
        QTest.mouseClick(page.copy, LEFT)
        self.assertIn("Background engine", QtGui.QGuiApplication.clipboard().text())
        self.assertTrue(wait_for(lambda: page.copy.text() == "Copy report", 5))

    def test_no_banned_words(self) -> None:
        window = self.window
        words = [f"{each.title} {each.note}" for each in window._all_commands() + window._clip_commands("")]
        words += [f"{button.text()} {button.toolTip()}" for button in window.findChildren(QtWidgets.QAbstractButton)]
        words += [label.text() for label in window.diagnostics_page.findChildren(QtWidgets.QLabel)]
        for banned in ("sidebar", "game bar", "·", "—", "→"):
            self.assertEqual([text for text in words if banned in text.lower()], [])


if __name__ == "__main__":
    unittest.main()
