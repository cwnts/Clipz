"""Take the pictures of the README: the real app, offscreen, with made-up clips.

    python packaging/make_screenshots.py                      all of them, into docs/images
    python packaging/make_screenshots.py home overlay         only these
    python packaging/make_screenshots.py --to /tmp/pictures   somewhere else

Needs Linux, PyQt6 and ffmpeg, and takes about half a minute. Everything happens in a temporary home folder with the library
of demo_library.py, so nothing that belongs to the person at this computer can get into a picture, and a running Clipz
never notices. No recorder and no game runs either: what they would report is made up below, in the form that
clipz/cli.py publishes, and the games in the clips are painted.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WIDTH, HEIGHT = 1440, 900
GAME = "Counter-Strike 2"
HOUR = 3600.0

# When the kills are in the demo clips, in seconds, and what the game would have called them.
PLAYS = {
    "Ace": [(1.6, "Kill"), (2.7, "Headshot"), (4.0, "TripleKill"), (5.9, "QuadKill"), (6.8, "Ace")],
    "TripleKill": [(1.9, "Kill"), (3.2, "Kill"), (4.6, "TripleKill")],
    "QuadKill": [(1.4, "Kill"), (2.6, "Headshot"), (4.1, "TripleKill"), (5.7, "QuadKill")],
    "BombDefuse": [(3.8, "BombDefuse")],
    "Advancement": [(3.5, "Advancement")],
    "Rampage": [(1.2, "Kill"), (2.1, "DoubleKill"), (3.3, "TripleKill"), (4.2, "UltraKill"), (5.1, "Rampage")],
}
# Games that the settings find: Steam's number, name, folder, and where the game looks for its settings.
INSTALLED = [
    ("730", GAME, "Counter-Strike Global Offensive", "game/csgo/cfg"),
    ("570", "Dota 2", "dota 2 beta", "game/dota/cfg"),
    ("440", "Team Fortress 2", "Team Fortress 2", "tf"),
    ("1245620", "ELDEN RING", "ELDEN RING", "Game"),
]


# ------------------------------------------------------------------ games that don't exist


@dataclass(frozen=True)
class Scene:
    """A place in a made-up game: the sky and a few skylines, the farthest first."""

    shape: str  # what the skylines are made of: town | hills | blocks
    sky: tuple[str, str]
    layers: tuple[str, str, str]
    sun: tuple[float, float, str]  # where it stands, as parts of the picture, and its colour
    screen: str  # what the game draws on top: shooter | journey | blocks | arena


# In the order in which demo_library.py makes the clips of a game.
SCENES = {
    GAME: [
        Scene("town", ("#e58d58", "#f9d9a0"), ("#d08d62", "#96543f", "#4a2a28"), (0.70, 0.36, "#fff3d0"), "shooter"),
        Scene("town", ("#7fb9d6", "#f2e6c9"), ("#d8c09a", "#a98560", "#5b4536"), (0.26, 0.24, "#fffbe8"), "shooter"),
        Scene("town", ("#a9bac4", "#e9ecea"), ("#a3b2b8", "#6c7f88", "#36444c"), (0.55, 0.30, "#ffffff"), "shooter"),
        Scene("town", ("#0d1936", "#42548c"), ("#2d3c6b", "#1b2648", "#0c1226"), (0.76, 0.22, "#e8edff"), "shooter"),
        Scene("town", ("#47305f", "#f39272"), ("#96546f", "#573152", "#251831"), (0.34, 0.44, "#ffe0b8"), "shooter"),
    ],
    "Elden Ring": [
        Scene("hills", ("#4a3d28", "#e7b557"), ("#b08740", "#6f522b", "#271e14"), (0.58, 0.38, "#fff0be"), "journey"),
        Scene("hills", ("#10162e", "#6a6cb0"), ("#434a86", "#272d5a", "#0f1228"), (0.30, 0.24, "#eef0ff"), "journey"),
    ],
    "Minecraft": [Scene("blocks", ("#6fb0ee", "#d4ebfb"), ("#9ccb86", "#63a34f", "#3f7134"), (0.78, 0.18, "#fff6c2"), "blocks")],
    "Dota 2": [Scene("hills", ("#1a0f30", "#8a4bb0"), ("#55307f", "#331d58", "#160c29"), (0.66, 0.30, "#f0dcff"), "arena")],
}


def skyline(shape: str, chance: random.Random, length: float, wide: float, tall: float) -> Any:
    """`length` pixels of roofs or hills that stand on y = 0. One of them is about `wide` and at most `tall`."""
    from PyQt6 import QtCore, QtGui

    path = QtGui.QPainterPath()
    path.setFillRule(QtCore.Qt.FillRule.WindingFill)
    deep, x = 720.0, 0.0
    if shape == "town":
        while x < length:
            width, height = wide * chance.uniform(0.5, 1.5), tall * chance.uniform(0.3, 1.0)
            path.addRect(x, -height, width, height + deep)
            extra = chance.random()
            if extra < 0.2:
                path.addEllipse(QtCore.QPointF(x + width / 2, -height), width * 0.34, width * 0.34)
            elif extra < 0.45:
                path.addRect(x + width * 0.62, -height - tall * 0.22, width * 0.16, tall * 0.3)
            x += width + chance.choice((0.0, 0.0, wide * 0.5))
        return path
    waves = [(1.0, 0.28, chance.uniform(0, 6)), (2.6, 0.15, chance.uniform(0, 6)), (6.3, 0.05, chance.uniform(0, 6))]
    step = 6.0 if shape == "hills" else wide / 4
    path.moveTo(0, deep)
    while x < length:
        height = tall * (0.52 + sum(size * math.sin(x / wide * often + begin) for often, size, begin in waves))
        if shape == "blocks":
            height = round(height / step) * step
            path.lineTo(x, -height)
        x += step
        path.lineTo(x, -height)
    path.lineTo(x, deep)
    path.closeSubpath()
    return path


def film(dest: Path, seconds: int, scene: Scene, kills: list[float]) -> None:
    """A walk through `scene` in which somebody is hit at each of `kills`, with the sound of a game and of a voice."""
    from PyQt6 import QtCore, QtGui

    from clipz.ui import fonts

    width, height, rate = 1280, 720, 30
    chance = random.Random(scene.sky[0])
    layers = []
    for index, colour in enumerate(scene.layers):
        speed = 22.0 * (index + 1) ** 1.7
        path = skyline(scene.shape, chance, width + speed * seconds + 40, 90 + 75 * index, height * (0.36 - 0.05 * index))
        layers.append((path, QtGui.QColor(colour), speed, height * (0.60 + 0.15 * index)))
    sky = QtGui.QLinearGradient(0, 0, 0, height * 0.7)
    sky.setColorAt(0.0, QtGui.QColor(scene.sky[0]))
    sky.setColorAt(1.0, QtGui.QColor(scene.sky[1]))
    sun = QtCore.QPointF(scene.sun[0] * width, scene.sun[1] * height)
    glow = QtGui.QRadialGradient(sun, 330)
    for place, strength in ((0.0, 190), (0.14, 170), (0.15, 90), (1.0, 0)):
        colour = QtGui.QColor(scene.sun[2])
        colour.setAlpha(strength)
        glow.setColorAt(place, colour)

    noise = "anoisesrc=colour=pink:amplitude=0.6:seed={},volume='{}':eval=frame"
    steps = "0.12+0.2*abs(sin(5*t))" + "".join(f"+0.8*between(t,{at},{at + 0.25})" for at in kills)
    voice = "0.5*max(0,sin(1.3*t)*sin(7*t))"
    dest.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{width}x{height}", "-r", str(rate), "-i", "-",
        "-f", "lavfi", "-i", noise.format(1, steps), "-f", "lavfi", "-i", noise.format(2, voice), "-t", str(seconds),
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(dest),
    ]  # fmt: skip
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        assert encoder.stdin is not None
        for number in range(seconds * rate):
            now = number / rate
            image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
            painter = QtGui.QPainter(image)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.fillRect(image.rect(), sky)
            painter.fillRect(image.rect(), glow)
            for path, colour, speed, ground in layers:
                painter.save()
                painter.translate(-20 - speed * now, ground + 3 * math.sin(now * 6) * speed / 140)
                painter.fillPath(path, colour)
                painter.restore()
            on_screen(painter, scene, QtCore.QRectF(image.rect()), now, kills, fonts)
            painter.end()
            bits = image.constBits()
            bits.setsize(image.sizeInBytes())
            encoder.stdin.write(bytes(bits))
    if encoder.returncode:
        raise SystemExit("ffmpeg could not make a demo clip.")


def on_screen(painter: Any, scene: Scene, area: Any, now: float, kills: list[float], fonts: Any) -> None:
    """What games draw over the picture."""
    from PyQt6 import QtCore, QtGui

    middle, bottom = area.center(), area.bottom()
    dark = QtGui.QColor(scene.layers[2]).darker(170)
    flags = QtCore.Qt.AlignmentFlag

    def bar(x: float, y: float, w: float, h: float, colour: Any, corner: float = 4) -> None:
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(colour))
        painter.drawRoundedRect(QtCore.QRectF(x, y, w, h), corner, corner)

    def figure(x: float, y: float, size: float, colour: Any) -> None:
        bar(x - size * 0.21, y - size * 0.72, size * 0.42, size * 0.72, colour, size * 0.13)
        painter.drawEllipse(QtCore.QPointF(x, y - size * 0.86), size * 0.15, size * 0.15)

    if scene.screen == "shooter":
        for number, at in enumerate(kills):
            if at - 1.1 < now < at:  # somebody runs into the crosshair
                figure(middle.x() + (at - now) * (190 if number % 2 else -190), middle.y() + 62, 118, dark)
        painter.setPen(QtGui.QPen(QtGui.QColor("#8dffb0"), 3))
        for x, y in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            painter.drawLine(middle + QtCore.QPointF(x * 7, y * 7), middle + QtCore.QPointF(x * 19, y * 19))
        if any(0 <= now - at < 0.3 for at in kills):
            painter.setPen(QtGui.QPen(QtGui.QColor("white"), 4))
            for x, y in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                painter.drawLine(middle + QtCore.QPointF(x * 14, y * 14), middle + QtCore.QPointF(x * 28, y * 28))
        painter.setFont(fonts.text(21, 600))
        lines = [number for number, at in enumerate(kills, start=1) if 0 <= now - at < 3.6]
        for row, number in enumerate(lines):
            line = QtCore.QRectF(26, 26 + row * 46, 210, 38)
            bar(line.x(), line.y(), line.width(), line.height(), QtGui.QColor(12, 12, 14, 200), 6)
            painter.setPen(QtGui.QColor("#8dffb0"))
            painter.drawText(line.adjusted(14, 0, 0, 0), flags.AlignLeft | flags.AlignVCenter, "You")
            painter.setPen(QtGui.QColor("white"))
            painter.drawText(line.adjusted(0, 0, -14, 0), flags.AlignRight | flags.AlignVCenter, f"Bot {number}")
            painter.setPen(QtGui.QPen(QtGui.QColor("#ff6b5e"), 3))
            painter.drawLine(QtCore.QPointF(line.x() + 72, line.center().y()), QtCore.QPointF(line.x() + 118, line.center().y()))
    elif scene.screen == "journey":
        figure(middle.x() - 40, bottom - 96 + 3 * math.sin(now * 9), 150, dark)
        for row, (long, colour) in enumerate(((430, "#a63a30"), (250, "#3d63ad"), (330, "#4f8f4c"))):
            bar(40, 34 + row * 20, long, 12, colour, 3)
    elif scene.screen == "blocks":
        for slot in range(9):
            chosen = slot == 2
            x = middle.x() - 9 * 27 + slot * 54
            bar(x, bottom - 72, 50, 50, "#f4f4f4" if chosen else "#6f6f6f", 2)
            bar(x + 5, bottom - 67, 40, 40, ("#7a5230", "#8f8f8f", "#58c4c0", "#a8743b")[slot % 4] if slot < 6 else "#3b3b3b", 2)
    else:
        figure(middle.x(), bottom - 190 + 3 * math.sin(now * 9), 120, dark)
        bar(middle.x() - 300, bottom - 104, 600, 90, QtGui.QColor(14, 10, 24, 225), 10)
        for slot, colour in enumerate(("#d9763b", "#8a4bb0", "#3f7fc4", "#c43f62")):
            bar(middle.x() - 128 + slot * 66, bottom - 94, 56, 44, colour, 6)
        bar(middle.x() - 128, bottom - 44, 254, 10, "#59b356", 3)
        bar(middle.x() - 128, bottom - 30, 254, 8, "#4a86d8", 3)


# ------------------------------------------------------------------ a computer that belongs to nobody


def move_in(home: Path) -> None:
    """Send everything that looks for the user's files to `home`. Has to happen before Clipz and Qt are imported."""
    folders = {"HOME": ".", "XDG_CONFIG_HOME": ".config", "XDG_DATA_HOME": ".local/share", "XDG_CACHE_HOME": ".cache"}
    for variable, folder in {**folders, "XDG_STATE_HOME": ".local/state", "XDG_RUNTIME_DIR": "run"}.items():
        (home / folder).mkdir(parents=True, exist_ok=True)
        os.environ[variable] = str(home / folder)
    (home / "run").chmod(0o700)
    for variable in list(os.environ):
        if variable.startswith(("QT_", "CLIPZ_", "CACHYCLIP_")) or variable in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY"):
            del os.environ[variable]
    screen = {"name": "screen", "x": 0, "y": 0, "width": WIDTH, "height": HEIGHT, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}
    (home / "screens.json").write_text(json.dumps({"screens": [screen]}), encoding="utf-8")
    os.environ["QT_QPA_PLATFORM"] = f"offscreen:configfile={home / 'screens.json'}"
    os.environ["QT_AUDIO_BACKEND"] = "pulseaudio"


def install_games(home: Path) -> None:
    """A Steam library whose games consist of a folder."""
    library = home / ".local/share/Steam/steamapps"
    for app_id, name, folder, settings in INSTALLED:
        (library / "common" / folder / settings).mkdir(parents=True)
        manifest = f'"AppState"\n{{\n\t"appid"\t"{app_id}"\n\t"name"\t"{name}"\n\t"installdir"\t"{folder}"\n}}\n'
        (library / f"appmanifest_{app_id}.acf").write_text(manifest, encoding="utf-8")


def make_library(home: Path) -> None:
    sys.path.insert(0, str(ROOT / "packaging"))
    import demo_library

    from clipz.config import data_dir

    left = {game: list(scenes) for game, scenes in SCENES.items()}

    def make_clip(dest: Path, seconds: int, _source: str) -> None:
        event = next((event for event in PLAYS if f"_{event}_" in dest.name), "")
        film(dest, seconds, left[dest.parent.name.replace("_", " ")].pop(0), [at for at, _label in PLAYS.get(event, [])])

    demo_library.make_clip = make_clip
    sys.argv = ["demo_library.py", str(home / "Videos/Clipz")]
    demo_library.main()

    connection = sqlite3.connect(data_dir() / "clips.db")
    with connection:
        connection.execute("UPDATE clips SET viewed_at = created_at + 600 WHERE created_at < ?", (time.time() - 12 * HOUR,))
        connection.execute("UPDATE clips SET favorite = 1 WHERE trigger_type IN ('QuadKill', 'Rampage')")
        for event, marks in PLAYS.items():
            connection.execute("UPDATE clips SET marks = ? WHERE trigger_type = ?", (json.dumps(marks), event))
        connection.execute(
            "INSERT INTO bookmarks (created_at, game, label) VALUES (?, ?, 'Highlight')", (time.time() - 1.85 * HOUR, GAME)
        )
    connection.close()


def settings() -> dict[str, Any]:
    from clipz import integrations
    from clipz.config import load_config, save_config

    cfg = load_config()
    cfg["general"].update(autostart_replay=False, auto_cleanup=False)
    cfg["recorder"]["resolution"] = "1920x1080"
    cfg["shortcuts"]["global_enabled"] = True
    cfg["ui"].update(animations=False, previews=False)
    save_config(cfg)
    integrations.ensure_all(cfg)  # what the app does by itself when it starts
    return cfg


def what_the_recorder_says() -> dict[str, Any]:
    """In the middle of a match."""
    now = time.time()
    return {
        "pid": os.getpid(),
        "updated": now,
        "started_at": now - 3 * HOUR,
        "game": {"name": GAME, "app_id": "730", "since": now - 2.4 * HOUR},
        "recorder": {"state": "recording", "running": True, "pid": None, "error": "", "game": GAME, "replay_seconds": 60, "warning": ""},
        "autoclip": {
            "enabled": True,
            "gsi": {"enabled": True, "host": "127.0.0.1", "port": 7421, "listening": True, "error": "", "last_payload_at": now - 1, "last_game": GAME},
            "watchers": [],
            "audio": {"enabled": False, "running": False, "error": ""},
            "last_event": {"game": GAME, "label": "Ace", "timestamp": now - 1.2 * HOUR},
            "events": 2,
            "source": {"game": GAME, "heard_at": now - 1, "problem": ""},
            "cues": 0,
        },
    }  # fmt: skip


def stand_in() -> None:
    """Take the place of everything outside the app: the recorder, the running game and the desktop's hotkeys."""
    from clipz import daemon
    from clipz.global_shortcuts import GlobalHotkeys, HotkeyState
    from clipz.ui import overlay_window
    from clipz.ui.overlay_session import Playing

    def apply(self: GlobalHotkeys, enabled: bool, sequences: dict[str, str]) -> None:
        self.enabled, self.error, self.backend = enabled, "", "your desktop"
        self.states = {action: HotkeyState("active" if enabled else "off") for action in sequences}
        self.changed.emit()

    GlobalHotkeys.apply = apply
    daemon.read_status = what_the_recorder_says
    overlay_window.look = lambda _cfg, _pid=0: Playing(GAME, time.time() - 2.4 * HOUR)


# ------------------------------------------------------------------ the app


def start() -> Any:
    """The application, dressed the way clipz/gui.py does it."""
    from PyQt6 import QtCore, QtGui, QtWidgets

    from clipz.gui import _apply_palette
    from clipz.theme import build_stylesheet
    from clipz.ui import fonts
    from clipz.ui.assets import ensure_assets

    app = QtWidgets.QApplication(["clipz"])
    fonts.load_fonts()
    app.setStyle("Fusion")
    _apply_palette(app, QtGui)
    app.setStyleSheet(build_stylesheet(ensure_assets()))
    QtCore.QSettings.setPath(QtCore.QSettings.Format.NativeFormat, QtCore.QSettings.Scope.UserScope, os.environ["XDG_CONFIG_HOME"])
    return app


def open_window() -> Any:
    from PyQt6 import QtGui

    from clipz.ui.window import ClipzWindow

    window = ClipzWindow(QtGui.QIcon())
    window.move(0, 0)
    window.resize(WIDTH, HEIGHT)
    window.show()
    window.activateWindow()
    return window


def wait(seconds: float) -> None:
    from PyQt6 import QtTest

    QtTest.QTest.qWait(round(seconds * 1000))


def wait_for(ready: Callable[[], bool], what: str, seconds: float = 60.0) -> None:
    end = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > end:
            raise SystemExit(f"Gave up waiting for {what}.")
        wait(0.05)


def wait_for_art(window: Any) -> None:
    """Until every picture that is asked for on the way has been made and drawn."""
    wait(0.5)
    wait_for(lambda: not window.art._queued and not window.art._pending, "the pictures of the clips")
    wait(0.8)


def clip_of(window: Any, event: str) -> dict[str, Any]:
    return next(clip for clip in window.library_page.library.clips if clip["trigger_type"] == event)


def frame_of(clip: dict[str, Any], seconds: float) -> Any:
    from PyQt6 import QtGui

    command = ["ffmpeg", "-loglevel", "error", "-ss", str(seconds), "-i", clip["filepath"], "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"]
    return QtGui.QImage.fromData(subprocess.run(command, check=True, capture_output=True, stdin=subprocess.DEVNULL).stdout)


# ------------------------------------------------------------------ the pictures


def home(window: Any) -> Any:
    window._go("home")
    wait_for_art(window)
    return window.grab()


def editor(window: Any) -> Any:
    from PyQt6 import QtCore, QtGui

    from clipz.edit import Caption
    from clipz.ui.canvas import frame_image

    page = window.editor_page
    window._open_in_editor(clip_of(window, "Ace"), autoplay=False)
    wait_for(lambda: not frame_image(page.playback.last_picture()).isNull(), "the first frame")
    wait_for_art(window)

    def cut(edit: Any) -> None:
        edit.start_at(0.9)
        edit.split(3.4)
        edit.split(4.7)
        edit.split(7.9)
        edit.remove(3)
        edit.parts[1].speed = 0.5
        edit.captions.append(Caption("Three down, two to go", 3.5, 4.7))

    page.desk.change(cut)
    page.open_tool("cut")
    page.playback.seek(4.3)
    wait_for_art(window)
    picture = window.grab()
    # The video is a window of its own as far as the desktop is concerned, and grab() leaves those out.
    if page.screen.currentWidget() is page.video:
        image = frame_image(page.playback.last_picture())
        size = image.size().scaled(page.video.size(), QtCore.Qt.AspectRatioMode.KeepAspectRatio)
        place = QtCore.QRect(QtCore.QPoint(0, 0), size)
        place.moveCenter(QtCore.QRect(page.video.mapTo(window, QtCore.QPoint(0, 0)), page.video.size()).center())
        painter = QtGui.QPainter(picture)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(place, image)
        painter.end()
    return picture


def auto_clipping(window: Any) -> Any:
    """The settings of the game that is being played, with the list of games at the top."""
    from PyQt6 import QtCore, QtWidgets

    window._open_settings_section("autoclip")
    wait_for_art(window)
    rules = window.settings_page.rules
    area = rules.parentWidget()
    while area is not None and not isinstance(area, QtWidgets.QScrollArea):
        area = area.parentWidget()
    if area is not None:
        area.verticalScrollBar().setValue(rules.mapTo(area.widget(), QtCore.QPoint(0, 0)).y())
        wait_for_art(window)
    return window.grab()


def overlay(window: Any) -> Any:
    from PyQt6 import QtCore, QtGui

    game = frame_of(clip_of(window, "Ace"), 1.0)
    window.overlay.open()
    wait_for_art(window)
    stage = window.overlay._stage
    glass = stage.grab()
    window.overlay.dismiss()
    # What the desktop does with the glass: put it over the game.
    picture = QtGui.QPixmap(WIDTH, HEIGHT)
    place = QtCore.QRect(QtCore.QPoint(0, 0), game.size().scaled(picture.size(), QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding))
    place.moveCenter(picture.rect().center())
    painter = QtGui.QPainter(picture)
    painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(place, game)
    painter.drawPixmap(0, 0, glass)
    painter.end()
    return picture


PICTURES: dict[str, Callable[[Any], Any]] = {
    "home": home,
    "editor": editor,
    "auto-clipping": auto_clipping,
    "overlay": overlay,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Take the pictures of the README with made-up clips.")
    parser.add_argument("pictures", nargs="*", metavar="picture", help=f"any of: {', '.join(PICTURES)} (default: all)")
    parser.add_argument("--to", type=Path, default=ROOT / "docs/images", help="folder for the pictures (default: docs/images)")
    args = parser.parse_args()
    unknown = [name for name in args.pictures if name not in PICTURES]
    if unknown:
        parser.error(f"there is no picture called {unknown[0]}, only {', '.join(PICTURES)}")
    folder = args.to.absolute()
    folder.mkdir(parents=True, exist_ok=True)

    failed: list[BaseException] = []

    def note(kind: type[BaseException], error: BaseException, trace: Any) -> None:
        failed.append(error)  # without a hook, PyQt ends the program at an error in a slot
        traceback.print_exception(kind, error, trace)

    sys.excepthook = note
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="clipz-pictures-") as temporary:
        home_folder = Path(temporary)
        move_in(home_folder)
        install_games(home_folder)
        _app = start()  # held on to until the end
        make_library(home_folder)
        settings()
        stand_in()
        window = open_window()
        wait(2.5)  # the window looks for games and new clips shortly after it opens
        for name in args.pictures or PICTURES:
            picture = PICTURES[name](window)
            if (picture.width(), picture.height()) != (WIDTH, HEIGHT) or not picture.save(str(folder / f"{name}.png")):
                raise SystemExit(f"{name}.png could not be made.")
            print(folder / f"{name}.png")
        window._quit_app()
        window._ui_settings.sync()  # Qt would write them after the folder is gone, and so bring it back
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
