"""Pictures of the games themselves, taken from Steam's own folders on this computer. Nothing is downloaded.

Steam keeps an icon, a cover, a banner and a logo of every game in the library. They tell games apart at a glance and
bring colour to an otherwise neutral window. A game without them gets a plain tile with its first letter.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtGui

from .. import detector
from ..games import canonical_game
from . import fonts
from .art import cover, finish

Qt = QtCore.Qt

# Known without looking at any manifest, so they work even when the game sits on a drive that is unplugged.
_APP_IDS = {"Counter-Strike 2": "730", "Dota 2": "570", "Team Fortress 2": "440"}
_FILES = {
    "cover": ("library_600x900.jpg", "library_capsule.jpg"),
    "hero": ("library_hero.jpg",),
    "logo": ("logo.png",),
}
_ICON_RE = re.compile(r"^[0-9a-f]{40}\.jpg$")
_TILES = ("#3b5b8c", "#5f7a3f", "#8a4a5f", "#3f7a6a", "#8a6a3a", "#4a6f8a", "#7a5a4a", "#55708a")


class GameArt(QtCore.QObject):
    """Answers by game name. `changed` fires once the installed games are known."""

    changed = QtCore.pyqtSignal()

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._ids: dict[str, str] = dict(_APP_IDS)
        self._paths: dict[tuple[str, str], Path | None] = {}
        self._pixmaps: dict[tuple[Any, ...], QtGui.QPixmap] = {}
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ which games there are

    def look_up(self, extra_libraries: list[Any] | None = None) -> None:
        """Read the names of the installed games in the background (a library can live on a sleeping drive)."""
        if self._thread is not None and self._thread.is_alive():
            return

        def work() -> None:
            try:
                found = {canonical_game(app.name): app.app_id for app in detector.steam_apps(extra_libraries)}
                if any(self._ids.get(name) != app_id for name, app_id in found.items()):
                    self._ids = {**self._ids, **found}
                    self._paths, self._pixmaps = {}, {}
                    self.changed.emit()
            except (OSError, RuntimeError):  # an unreadable library, or the app is closing
                pass

        self._thread = threading.Thread(target=work, name="clipz-game-art", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    # ------------------------------------------------------------------ files

    def path(self, game: str, kind: str) -> Path | None:
        """The file for `kind` (icon, cover, hero or logo), or None."""
        key = (canonical_game(game), kind)
        if key not in self._paths:
            app_id = self._ids.get(key[0], "")
            self._paths[key] = self._find(app_id, kind) if app_id else None
        return self._paths[key]

    @staticmethod
    def _find(app_id: str, kind: str) -> Path | None:
        if kind == "icon":
            themes = Path.home() / ".local/share/icons/hicolor"  # Steam installs sharp ones here on Linux
            for size in (256, 128, 96, 64):
                file = themes / f"{size}x{size}/apps/steam_icon_{app_id}.png"
                if file.is_file():
                    return file
        for root in detector.steam_root_candidates():
            cache = root / "appcache/librarycache"
            folder = cache / app_id
            try:
                if kind == "icon":
                    icons = [file for file in folder.iterdir() if _ICON_RE.match(file.name)] if folder.is_dir() else []
                    old = cache / f"{app_id}_icon.jpg"
                    if icons or old.is_file():
                        return icons[0] if icons else old
                    continue
                for name in _FILES[kind]:
                    for file in (folder / name, cache / f"{app_id}_{name}", *folder.glob(f"*/{name}")):
                        if file.is_file():
                            return file
            except OSError:
                continue
        return None

    # ------------------------------------------------------------------ pictures

    def icon(self, game: str, size: int, ratio: float = 1.0) -> QtGui.QPixmap:
        """A rounded tile: the game's icon, or its first letter on a colour that always belongs to that game."""
        key = ("icon", game, size, ratio)
        if key not in self._pixmaps:
            pixels = round(size * ratio)
            file = self.path(game, "icon")
            image = cover(QtGui.QImage(str(file)), pixels, pixels) if file else QtGui.QImage()
            if image.isNull():
                image = self._letter(game, pixels)
            self._pixmaps[key] = self._pixmap(finish(image, pixels * 0.22, False), ratio)
        return self._pixmaps[key]

    def poster(self, game: str, width: int, height: int, ratio: float = 1.0) -> QtGui.QPixmap | None:
        """The game's cover, cropped to fill the size, or None when there is none."""
        key = ("poster", game, width, height, ratio)
        if key not in self._pixmaps:
            file = self.path(game, "cover")
            image = cover(QtGui.QImage(str(file)), round(width * ratio), round(height * ratio)) if file else QtGui.QImage()
            if image.isNull():
                return None
            self._pixmaps[key] = self._pixmap(finish(image, 12 * ratio, False), ratio)
        return self._pixmaps[key]

    def haze(self, game: str) -> QtGui.QImage | None:
        """The banner reduced to soft colour, for behind a page's heading."""
        file = self.path(game, "hero")
        image = QtGui.QImage(str(file)) if file else QtGui.QImage()
        if image.isNull():
            return None
        smooth = Qt.TransformationMode.SmoothTransformation
        for width in (160, 24):  # shrinking in two steps averages properly; growing it again is the blur
            image = image.scaledToWidth(width, smooth)
        return image.scaledToWidth(480, smooth).convertToFormat(QtGui.QImage.Format.Format_ARGB32_Premultiplied)

    @staticmethod
    def _letter(game: str, pixels: int) -> QtGui.QImage:
        image = QtGui.QImage(pixels, pixels, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QtGui.QColor(_TILES[sum(map(ord, game)) % len(_TILES)]))
        letter = next((sign for sign in game if sign.isalnum()), "?").upper()
        painter = QtGui.QPainter(image)
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing)
        painter.setFont(fonts.text(pixels * 0.56, 700))
        painter.setPen(QtGui.QColor("#ffffff"))
        painter.drawText(image.rect(), Qt.AlignmentFlag.AlignCenter.value, letter)
        painter.end()
        return image

    @staticmethod
    def _pixmap(image: QtGui.QImage, ratio: float) -> QtGui.QPixmap:
        pixmap = QtGui.QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(ratio)
        return pixmap
